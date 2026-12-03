"""Modelagem estocástica (distribuições Triangular e Uniforme) e executor de replicações Monte Carlo.

Regras principais:
- **Chave liga/desliga:** quando `estocastico_ativo = nao` (padrão), todo o simulador roda em modo
  100% determinístico para auditoria (usando apenas a coluna `valor` da aba `Parametros`).
- **Distribuições na planilha:** `fixo` (ou vazio), `triangular` e `uniforme`.
  Nas colunas `distribuicao | parametro_1 | parametro_2`, `valor` representa a moda (ou valor
  determinístico), `parametro_1` o mínimo e `parametro_2` o máximo, na mesma unidade de `valor`.
- **Respeito à Capitania:** velocidades livres sorteadas por trecho continuam sempre limitadas
  pelo menor valor entre a velocidade sorteada do comboio, `vel_max_nos` do `.gpkg` e `vel_max_margem_nos`.
"""
from __future__ import annotations

import copy
import math
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from .carregador import Grafo
    from .entrada import Entrada
    from .frota import Comboio
    from .parametros import Parametros

TIPOS_DISTRIBUICAO = ("fixo", "triangular", "uniforme")

# Valores críticos bilaterais t_{0,975, gl} para intervalo de confiança de 95% (sem depender de scipy).
_TABELA_T95: dict[int, float] = {
    1: 12.706205, 2: 4.302653, 3: 3.182446, 4: 2.776445, 5: 2.570582,
    6: 2.446912, 7: 2.364624, 8: 2.306004, 9: 2.262157, 10: 2.228139,
    11: 2.200985, 12: 2.178813, 13: 2.160369, 14: 2.144787, 15: 2.131450,
    16: 2.119905, 17: 2.109816, 18: 2.100922, 19: 2.093024, 20: 2.085963,
    21: 2.079614, 22: 2.073873, 23: 2.068658, 24: 2.063899, 25: 2.059539,
    26: 2.055529, 27: 2.051831, 28: 2.048407, 29: 2.045230, 30: 2.042272,
    40: 2.021075, 60: 2.000298, 120: 1.979930,
}


def _t_critico_95(gl: int) -> float:
    """Retorna o valor crítico bilateral t_{0,975, gl} para IC 95% (interpola em 1/gl acima de 30)."""
    if gl <= 0:
        return 0.0
    if gl in _TABELA_T95:
        return _TABELA_T95[gl]
    if gl > 120:
        return 1.959964 + (1.979930 - 1.959964) * (120.0 / gl)
    pontos = sorted(_TABELA_T95)
    lo = max(k for k in pontos if k < gl)
    hi = min(k for k in pontos if k > gl)
    w = (1.0 / gl - 1.0 / lo) / (1.0 / hi - 1.0 / lo)
    return _TABELA_T95[lo] + w * (_TABELA_T95[hi] - _TABELA_T95[lo])


# ------------------------------------------------------------------------------------------ distribuições e perfil
@dataclass(frozen=True)
class Distribuicao:
    """Especificação de uma variável aleatória (`fixo`, `triangular` ou `uniforme`) na unidade interna."""
    tipo: str
    minimo: float
    moda: float
    maximo: float

    @classmethod
    def fixa(cls, valor: float) -> "Distribuicao":
        v = float(valor)
        return cls("fixo", v, v, v)

    def amostrar(self, rng: random.Random) -> float:
        """Sorteia um valor usando `rng`; no caso `fixo` devolve `moda` sem consumir `rng`."""
        if self.tipo == "fixo" or abs(self.maximo - self.minimo) <= 1e-12:
            return self.moda
        if self.tipo == "uniforme":
            return rng.uniform(self.minimo, self.maximo)
        if self.tipo == "triangular":
            # Python stdlib: rng.triangular(low, high, mode)
            return rng.triangular(self.minimo, self.maximo, self.moda)
        raise ValueError(f"Distribuição desconhecida: {self.tipo!r}")


@dataclass
class PerfilEstocastico:
    """Conjunto de distribuições ativas para parâmetros operacionais e vazões de terminais."""
    parametros: dict[str, Distribuicao] = field(default_factory=dict)
    vazao_terminais: dict[str, Distribuicao] = field(default_factory=dict)

    def amostrar_campo(self, campo: str, padrao: float, rng: random.Random) -> float:
        """Sorteia o atributo interno `campo` de `Parametros` (ou devolve `padrao` se fixo)."""
        dist = self.parametros.get(campo)
        if dist is None:
            return padrao
        return max(0.0, float(dist.amostrar(rng)))

    def amostrar_ciclo_eclusa_s(self, tempo_enchimento_s: float, n_camaras: int,
                                params: "Parametros", rng: random.Random) -> float:
        """Sorteia um ciclo completo da eclusa = enchimento * fator + portões/amarrações de cada câmara."""
        fator = max(0.01, self.amostrar_campo("eclusa_fator_enchimento", params.eclusa_fator_enchimento, rng))
        total = tempo_enchimento_s * fator
        for _ in range(n_camaras):
            total += self.amostrar_campo("eclusa_portao_montante_s", params.eclusa_portao_montante_s, rng)
            total += self.amostrar_campo("eclusa_portao_jusante_s", params.eclusa_portao_jusante_s, rng)
            total += self.amostrar_campo("eclusa_amarracao_montante_s", params.eclusa_amarracao_montante_s, rng)
            total += self.amostrar_campo("eclusa_amarracao_jusante_s", params.eclusa_amarracao_jusante_s, rng)
        return max(0.0, total)

    def amostrar_reposicionamento_s(self, reposicionamento_s: float, params: "Parametros",
                                    rng: random.Random) -> float:
        """Sorteia o tempo de reposicionamento vazio multiplicando pelo mesmo fator de enchimento."""
        fator = max(0.01, self.amostrar_campo("eclusa_fator_enchimento", params.eclusa_fator_enchimento, rng))
        return max(0.0, reposicionamento_s * fator)

    def amostrar_vazao_terminal_t_h(self, estrutura_id: str, vazao_base_t_h: float,
                                    params: "Parametros", rng: random.Random) -> float:
        """Sorteia a vazão efetiva de operação no berço (própria do terminal ou via `terminal_fator_vazao`)."""
        dist = self.vazao_terminais.get(estrutura_id)
        if dist is not None:
            return max(0.01, float(dist.amostrar(rng)))
        fator = max(0.01, self.amostrar_campo("terminal_fator_vazao", params.terminal_fator_vazao, rng))
        return max(0.01, vazao_base_t_h * fator)

    def amostrar_vel_comboio_nos(self, comboio: "Comboio", params: "Parametros", carregado: bool,
                                 rng: random.Random) -> float:
        """Sorteia a velocidade nominal do comboio (em nós) para o trecho, respeitando o modelo do empurrador."""
        emp = comboio.empurrador
        if carregado:
            v = self.amostrar_campo("vel_carregado_nos", params.vel_carregado_nos, rng)
            if emp.vel_carregado_nos is not None and params.vel_carregado_nos > 0:
                v = emp.vel_carregado_nos * (v / params.vel_carregado_nos)
        else:
            v = self.amostrar_campo("vel_vazio_nos", params.vel_vazio_nos, rng)
            if emp.vel_vazio_nos is not None and params.vel_vazio_nos > 0:
                v = emp.vel_vazio_nos * (v / params.vel_vazio_nos)
        return max(0.05, float(v))


# ------------------------------------------------------------------------------------------ estatística e Monte Carlo
def resumo_estatistico(valores: list[float]) -> dict:
    """Calcula média, desvio-padrão amostral, erro-padrão, IC 95% (t de Student), mínimo e máximo."""
    n = len(valores)
    if n == 0:
        return {"n": 0, "media": 0.0, "desvio_padrao": 0.0, "erro_padrao": 0.0,
                "ic95_meia_largura": 0.0, "ic95_inf": 0.0, "ic95_sup": 0.0, "minimo": 0.0, "maximo": 0.0}
    media = sum(valores) / n
    if n >= 2:
        var = sum((x - media) ** 2 for x in valores) / (n - 1)
        dp = math.sqrt(var)
        ep = dp / math.sqrt(n)
        meia = _t_critico_95(n - 1) * ep
    else:
        dp = ep = meia = 0.0
    return {
        "n": n,
        "media": media,
        "desvio_padrao": dp,
        "erro_padrao": ep,
        "ic95_meia_largura": meia,
        "ic95_inf": media - meia,
        "ic95_sup": media + meia,
        "minimo": min(valores),
        "maximo": max(valores),
    }


def t_pareado_pvalor(difs: list[float]) -> tuple[float, float]:
    """Estatística t pareada bilateral e p-valor exato (via scipy.stats.t ou aproximação de Cornfield-Tukey)."""
    n = len(difs)
    if n < 2:
        return 0.0, 1.0
    media = sum(difs) / n
    var = sum((x - media) ** 2 for x in difs) / (n - 1)
    if var <= 1e-18:
        return (math.copysign(float("inf"), media) if abs(media) > 1e-12 else 0.0), (0.0 if abs(media) > 1e-12 else 1.0)
    se = math.sqrt(var / n)
    t_stat = media / se
    try:
        from scipy.stats import t as student_t
        pval = float(2.0 * student_t.sf(abs(t_stat), df=n - 1))
    except ImportError:
        gl = n - 1
        z = abs(t_stat) * (1.0 - 1.0 / (4.0 * gl)) / math.sqrt(1.0 + (t_stat ** 2) / (2.0 * gl))
        pval = float(math.erfc(z / math.sqrt(2.0)))
    return float(t_stat), min(1.0, max(0.0, pval))


def aplicar_holm_bonferroni(pvalores: list[float]) -> list[float]:
    """Ajusta uma família de p-valores pelo procedimento sequencial de Holm-Bonferroni."""
    m = len(pvalores)
    if m == 0:
        return []
    ordem = sorted(range(m), key=lambda i: pvalores[i])
    ajustados = [0.0] * m
    acum_max = 0.0
    for pos, idx in enumerate(ordem):
        p_adj = min(1.0, pvalores[idx] * (m - pos))
        acum_max = max(acum_max, p_adj)
        ajustados[idx] = acum_max
    return ajustados


def extrair_metricas_replicacao(kpis: dict) -> dict[str, float]:
    """Extrai o dicionário plano de TODAS as métricas escalares globais de uma replicação a partir de `ctx.kpis()`."""
    g = kpis["geral"]
    coord = kpis["coordenacao"]
    aud = kpis.get("auditoria_velocidade", {})
    viagens = list(kpis.get("viagens", {}).values())
    ciclos = [v["tempo_ciclo_h"] for v in viagens]
    dists = [v["distancia_km"] for v in viagens]
    ests = list(kpis.get("estruturas", {}).values())
    terms = list(kpis.get("terminais", {}).values())
    zonas = list(kpis.get("zonas_criticas", {}).values())

    eclusas = [d for d in ests if d.get("tipo") == "eclusa" or (not d.get("tipo") and d.get("eclusagens", 0) > 0)]
    travs = [d for d in ests if d not in eclusas]
    fila_ecl = sum(d["espera_fila_total_s"] for d in eclusas) / 3600.0
    fila_trav = sum(d["espera_fila_total_s"] for d in travs) / 3600.0
    fila_est = fila_ecl + fila_trav
    fila_term = sum(d["espera_fila_total_s"] for d in terms) / 3600.0
    tempo_pe = sum(d.get("tempo_espera_pe_s", 0.0) for d in ests) / 3600.0
    fila_tot = fila_est + fila_term
    pcts_fila_term_ciclo = [
        (float(v.get("fila_terminal_origem_s", 0.0)) + float(v.get("fila_terminal_destino_s", 0.0))) / float(v["tempo_ciclo_s"])
        for v in viagens if float(v.get("tempo_ciclo_s", 0.0)) > 0
    ]
    pct_ciclo_fila_term = (sum(pcts_fila_term_ciclo) / len(pcts_fila_term_ciclo)) if pcts_fila_term_ciclo else 0.0
    pct_fila_tot_term = (fila_term / fila_tot) if fila_tot > 0 else 0.0
    n_ecl = float(coord["total_eclusagens"])
    n_ecl_v = float(coord["total_eclusagens_vazias"])

    m = {
        "tempo_total_s": float(g["tempo_total_s"]),
        "tempo_total_h": float(g["tempo_total_h"]),
        "tempo_total_dias": float(g["tempo_total_h"]) / 24.0,
        "total_eventos": float(g["total_eventos"]),
        "distancia_total_km": float(g["distancia_total_km"]),
        "tonelagem_carregada_t": float(g["tonelagem_carregada_t"]),
        "tonelagem_descarregada_t": float(g["tonelagem_descarregada_t"]),
        "n_viagens": float(len(viagens)),
        "tempo_ciclo_medio_h": float(sum(ciclos) / len(ciclos)) if ciclos else 0.0,
        "tempo_ciclo_min_h": float(min(ciclos)) if ciclos else 0.0,
        "tempo_ciclo_max_h": float(max(ciclos)) if ciclos else 0.0,
        "distancia_media_viagem_km": float(sum(dists) / len(dists)) if dists else 0.0,
        "total_eclusagens": n_ecl,
        "total_eclusagens_vazias": n_ecl_v,
        "pct_eclusagens_vazias": (n_ecl_v / n_ecl) if n_ecl > 0 else 0.0,
        "total_travessias": float(coord["total_travessias"]),
        "total_travessias_vazias": float(coord["total_travessias_vazias"]),
        "total_desmembramentos": float(sum(d["desmembramentos"] for d in ests)),
        "total_reposicionamentos": float(sum(d["reposicionamentos"] for d in ests)),
        "n_pareamentos": float(coord["n_pareamentos"]),
        "passagens_com_coordenacao": float(coord["passagens_com_coordenacao"]),
        "passagens_sem_coordenacao": float(coord["passagens_sem_coordenacao"]),
        "passagens_economizadas": float(coord["passagens_economizadas"]),
        "eclusagens_economizadas_pares": float(coord.get("eclusagens_economizadas_pares", 0)),
        "travessias_economizadas_pares": float(coord.get("travessias_economizadas_pares", 0)),
        "esperas_parceiro": float(coord["esperas_parceiro"]),
        "parceiros_nao_vieram": float(coord["parceiros_nao_vieram"]),
        "espera_parceiro_sucesso_h": float(coord.get("espera_parceiro_sucesso_s", 0.0)) / 3600.0,
        "espera_parceiro_expirada_h": float(coord.get("espera_parceiro_expirada_s", 0.0)) / 3600.0,
        "espera_parceiro_total_h": float(coord.get("espera_parceiro_total_s", 0.0)) / 3600.0,
        "vel_comercial_transito_media_kmh": float(g.get("vel_comercial_transito_media_kmh", 0.0)),
        "vel_comercial_ciclo_livre_media_kmh": float(g.get("vel_comercial_ciclo_livre_media_kmh", 0.0)),
        "vel_comercial_efetiva_media_kmh": float(g.get("vel_comercial_efetiva_media_kmh", 0.0)),
        "fila_eclusas_h": float(fila_ecl),
        "fila_travessias_h": float(fila_trav),
        "fila_estruturas_h": float(fila_est),
        "fila_terminais_h": float(fila_term),
        "fila_total_h": float(fila_tot),
        "pct_ciclo_fila_terminais": float(pct_ciclo_fila_term),
        "pct_fila_total_nos_terminais": float(pct_fila_tot_term),
        "tempo_espera_pe_total_h": float(tempo_pe),
        "passagens_zonas": float(sum(z["passagens"] for z in zonas)),
        "tempo_dentro_zonas_h": float(sum(z["tempo_dentro_total_s"] for z in zonas) / 3600.0),
        "esperas_zonas": float(sum(z["esperas"] for z in zonas)),
        "espera_zonas_h": float(sum(z["espera_total_s"] for z in zonas) / 3600.0),
        "reducoes_velocidade_zonas": float(sum(z["reducoes_velocidade"] for z in zonas)),
        "atraso_previsto_zonas_h": float(sum(z["atraso_previsto_total_s"] for z in zonas) / 3600.0),
        "arcos_percorridos": float(aud.get("arcos_percorridos", 0)),
        "arcos_velocidade_assumida": float(aud.get("arcos_velocidade_assumida", 0)),
        "pct_distancia_assumida": float(aud.get("pct_distancia_assumida", 0.0)),
    }
    if kpis.get("demanda"):
        dem = kpis["demanda"]
        m.update({
            "volume_planejado_t": float(dem["volume_planejado_t"]),
            "volume_entregue_t": float(dem["volume_entregue_t"]),
            "saldo_restante_t": float(dem["saldo_restante_t"]),
            "pct_entregue": float(dem["pct_entregue"]),
            "viagens_cheias": float(dem["viagens_cheias"]),
            "viagens_parciais": float(dem["viagens_parciais"]),
        })
    return m


# ------------------------------------------------------------------------------------------ extratores por entidade (unidade amigável)
def _tabela_estruturas_rep(kpis: dict) -> dict[str, dict]:
    saida: dict[str, dict] = {}
    for eid, d in kpis.get("estruturas", {}).items():
        saida[eid] = {
            "nome": d.get("nome", eid),
            "tipo": d.get("tipo", ""),
            "autorizacoes": float(d["autorizacoes"]),
            "passagens": float(d.get("passagens", d["eclusagens"] + d["travessias"])),
            "utilizacao": float(d["utilizacao"]),
            "utilizacao_so_camara": float(d.get("utilizacao_so_camara", 0.0)),
            "pct_ocupacao_camara": float(d.get("pct_ocupacao_camara", 0.0)),
            "pct_ocupacao_deslocamento_pe": float(d.get("pct_ocupacao_deslocamento_pe", 0.0)),
            "tempo_ocupado_h": float(d["tempo_ocupado_s"]) / 3600.0,
            "horas_camara_h": float(d.get("tempo_camara_s", 0.0)) / 3600.0,
            "horas_deslocamento_pe_h": float(d.get("tempo_deslocamento_pe_s", 0.0)) / 3600.0,
            "espera_fila_total_h": float(d["espera_fila_total_s"]) / 3600.0,
            "espera_fila_media_min": float(d["espera_fila_media_s"]) / 60.0,
            "espera_fila_max_h": float(d["espera_fila_max_s"]) / 3600.0,
            "tempo_espera_pe_h": float(d["tempo_espera_pe_s"]) / 3600.0,
            "espera_parceiro_total_h": float(d.get("espera_parceiro_total_s", 0.0)) / 3600.0,
            "desmembramentos": float(d["desmembramentos"]),
            "eclusagens": float(d["eclusagens"]),
            "eclusagens_vazias": float(d["eclusagens_vazias"]),
            "travessias": float(d["travessias"]),
            "travessias_vazias": float(d["travessias_vazias"]),
            "reposicionamentos": float(d["reposicionamentos"]),
            "pareamentos": float(d["pareamentos"]),
        }
    return saida


def _tabela_terminais_rep(kpis: dict) -> dict[str, dict]:
    saida: dict[str, dict] = {}
    for eid, d in kpis.get("terminais", {}).items():
        row = {
            "nome": d.get("nome", eid),
            "n_bercos": float(d["n_bercos"]),
            "operacoes": float(d["operacoes"]),
            "carregamentos": float(d["carregamentos"]),
            "descarregamentos": float(d["descarregamentos"]),
            "tonelagem_movimentada_t": float(d["tonelagem_movimentada_t"]),
            "utilizacao_bercos": float(d["utilizacao_bercos"]),
            "tempo_operacao_total_h": float(d["tempo_operacao_total_s"]) / 3600.0,
            "tempo_berco_ocupado_h": float(d["tempo_berco_ocupado_s"]) / 3600.0,
            "espera_fila_total_h": float(d["espera_fila_total_s"]) / 3600.0,
            "espera_fila_media_h": float(d["espera_fila_media_s"]) / 3600.0,
            "espera_fila_max_h": float(d["espera_fila_max_s"]) / 3600.0,
        }
        for prod, ton in d.get("tonelagem_por_produto", {}).items():
            row[f"ton_{prod}_t"] = float(ton)
        saida[eid] = row
    return saida


def _tabela_zonas_rep(kpis: dict) -> dict[str, dict]:
    return {
        zid: {
            "passagens": float(z["passagens"]),
            "tempo_dentro_total_h": float(z["tempo_dentro_total_s"]) / 3600.0,
            "esperas": float(z["esperas"]),
            "espera_total_min": float(z["espera_total_s"]) / 60.0,
            "espera_max_min": float(z["espera_max_s"]) / 60.0,
            "reducoes_velocidade": float(z["reducoes_velocidade"]),
            "atraso_previsto_total_min": float(z["atraso_previsto_total_s"]) / 60.0,
        }
        for zid, z in kpis.get("zonas_criticas", {}).items()
    }


def _tabela_empresas_rep(kpis: dict) -> dict[str, dict]:
    return {emp: {k: float(v) for k, v in d.items()} for emp, d in kpis.get("empresas", {}).items()}


def _tabela_comboios_rep(kpis: dict) -> dict[str, dict]:
    return {
        cid: {k: (v if k == "empresa" else float(v)) for k, v in d.items()}
        for cid, d in kpis.get("comboios", {}).items()
    }


def _tabela_demanda_rep(kpis: dict, chave: str) -> dict:
    dem = kpis.get("demanda") or {}
    return {k: {mk: float(mv) for mk, mv in d.items()} for k, d in dem.get(chave, {}).items()}


def _tabela_obras_arte_rep(kpis: dict) -> dict[str, dict]:
    return {
        cat: {mk: float(mv) for mk, mv in d.items()}
        for cat, d in (kpis.get("obras_arte") or {}).items()
    }


def _tabela_mensal_eclusas_rep(kpis: dict) -> dict[str, dict]:
    um = kpis.get("utilizacao_mensal") or {}
    saida: dict[str, dict] = {}
    for r in um.get("eclusas", []):
        ch = f"{r['estrutura_id']}_M{int(r['mes']):02d}"
        saida[ch] = {
            "estrutura_id": r["estrutura_id"],
            "nome": r["nome"],
            "mes_nome": r["mes_nome"],
            "mes": float(r["mes"]),
            "horas_disponiveis_h": float(r["horas_disponiveis_h"]),
            "horas_ocupadas_h": float(r["horas_ocupadas_h"]),
            "utilizacao": float(r["utilizacao"]),
            "horas_camara_h": float(r["horas_camara_h"]),
            "utilizacao_so_camara": float(r["utilizacao_so_camara"]),
            "passagens": float(r["passagens"]),
            "desmembramentos": float(r["desmembramentos"]),
            "fila_total_h": float(r["fila_total_h"]),
        }
    return saida


def _tabela_mensal_terminais_rep(kpis: dict) -> dict[str, dict]:
    um = kpis.get("utilizacao_mensal") or {}
    saida: dict[str, dict] = {}
    for r in um.get("terminais", []):
        ch = f"{r['estrutura_id']}_{r['berco']}_M{int(r['mes']):02d}"
        saida[ch] = {
            "estrutura_id": r["estrutura_id"],
            "nome": r["nome"],
            "berco": r["berco"],
            "mes_nome": r["mes_nome"],
            "mes": float(r["mes"]),
            "horas_disponiveis_h": float(r["horas_disponiveis_h"]),
            "horas_ocupadas_h": float(r["horas_ocupadas_h"]),
            "utilizacao_berco": float(r["utilizacao_berco"]),
            "operacoes": float(r["operacoes"]),
            "tonelagem_movimentada_t": float(r["tonelagem_movimentada_t"]),
            "fila_terminal_total_h": float(r["fila_terminal_total_h"]),
        }
    return saida


def _agregar_entidades_mc(mapas_por_rep: list[dict], nome_chave: str,
                          campos_texto: tuple[str, ...] = ()) -> list[dict]:
    """Agrega `{entidade -> {metrica: valor}}` em N replicações para média, dp, IC 95%, mín e máx."""
    chaves = sorted({k for m in mapas_por_rep for k in m})
    if not chaves:
        return []
    textos_set = set(campos_texto)
    num_keys: list[str] = []
    vistos: set[str] = set()
    for m in mapas_por_rep:
        for d in m.values():
            for k, v in d.items():
                if k not in textos_set and k not in vistos and isinstance(v, (int, float)):
                    vistos.add(k)
                    num_keys.append(k)
    linhas: list[dict] = []
    for c in chaves:
        row: dict = {nome_chave: c}
        for ct in campos_texto:
            row[ct] = next((m[c].get(ct, "") for m in mapas_por_rep if c in m and m[c].get(ct)), "")
        for nk in num_keys:
            vals = [float(m[c].get(nk, 0.0)) if c in m else 0.0 for m in mapas_por_rep]
            st = resumo_estatistico(vals)
            row[f"{nk}_media"] = st["media"]
            row[f"{nk}_dp"] = st["desvio_padrao"]
            row[f"{nk}_ic95"] = st["ic95_meia_largura"]
            row[f"{nk}_min"] = st["minimo"]
            row[f"{nk}_max"] = st["maximo"]
        linhas.append(row)
    return linhas


def _metadados_rodada(entrada: "Entrada", n_replicacoes: int, s0: int, sementes: list[int],
                      estocastico: bool, coord: bool, until_s: Optional[float], bissexto: bool,
                      aquecimento_extra_s: Optional[float]) -> dict:
    p = entrada.parametros
    dists = {
        k: f"{d.tipo}({d.minimo:g}; {d.moda:g}; {d.maximo:g})"
        for k, d in sorted(entrada.estocastico.parametros.items())
    }
    return {
        "n_replicacoes": n_replicacoes,
        "semente_inicial": s0,
        "sementes": ", ".join(map(str, sementes)),
        "estocastico_ativo": bool(estocastico),
        "coordenacao_ativa": coord,
        "escopo_coordenacao": p.escopo_coordenacao,
        "politica_eclusa": p.politica_eclusa,
        "politica_travessia": p.politica_travessia,
        "politica_terminal": p.politica_terminal,
        "politica_zona_critica": p.politica_zona_critica,
        "politica_berco_terminal": p.politica_berco_terminal,
        "janela_coordenacao_min": p.janela_coordenacao_s / 60.0,
        "janela_zona_min": p.janela_zona_s / 60.0,
        "aquecimento_dias": p.aquecimento_s / 86400.0,
        "aquecimento_extra_dias": (aquecimento_extra_s / 86400.0) if aquecimento_extra_s else 0.0,
        "partida_escalonada": bool(p.partida_escalonada),
        "modo_despacho": p.modo_despacho,
        "until_dias": (until_s / 86400.0) if until_s else None,
        "bissexto": bissexto,
        "n_comboios_frota": len(entrada.comboios),
        "granularidade_demanda": "mensal" if getattr(entrada, "demanda", None) else "viagens_explicitas",
        "distribuicoes_ativas": "; ".join(f"{k}={v}" for k, v in dists.items()) if estocastico else "modo_deterministico",
    }


def rodar_replicacoes(
    grafo: "Grafo",
    entrada: "Entrada",
    n_replicacoes: int = 10,
    semente_inicial: Optional[int] = None,
    coordenacao: Optional[bool] = None,
    estocastico: bool = True,
    until_s: Optional[float] = None,
    bissexto: bool = False,
    aquecimento_extra_s: Optional[float] = None,
    progresso: bool = False,
    rotulo_progresso: str = "MC",
) -> dict:
    """Executa `n_replicacoes` independentes variando `semente = semente_inicial + i` (sem mutar `entrada`),
    consolidando métricas globais e todas as seções detalhadas de KPIs (estruturas, terminais, zonas,
    empresas, comboios, demanda e regime pós-aquecimento opcional)."""
    from .simulacao import rodar_entrada

    if n_replicacoes < 1:
        raise ValueError(f"n_replicacoes deve ser >= 1 ({n_replicacoes})")
    s0 = int(entrada.parametros.semente) if semente_inicial is None else int(semente_inicial)
    coord_eff = entrada.parametros.coordenacao_ativa if coordenacao is None else bool(coordenacao)

    sementes: list[int] = []
    replicacoes: list[dict[str, float]] = []
    rep_est, rep_term, rep_zc, rep_emp, rep_comb, rep_dmes, rep_dprod = [], [], [], [], [], [], []
    rep_oa, rep_mecl, rep_mterm = [], [], []
    aq_mets, aq_est, aq_term = [], [], []
    tem_aq_extra = aquecimento_extra_s is not None and aquecimento_extra_s > 0

    for i in range(n_replicacoes):
        s = s0 + i
        ent_i = copy.deepcopy(entrada)
        ent_i.parametros.semente = s
        ent_i.parametros.estocastico_ativo = bool(estocastico)
        ctx = rodar_entrada(grafo, ent_i, coordenacao=coord_eff, estocastico=estocastico,
                            until_s=until_s, bissexto=bissexto)
        k = ctx.kpis()
        met = extrair_metricas_replicacao(k)
        met["replicacao"] = float(i + 1)
        met["semente"] = float(s)
        sementes.append(s)
        replicacoes.append(met)

        rep_est.append(_tabela_estruturas_rep(k))
        rep_term.append(_tabela_terminais_rep(k))
        rep_zc.append(_tabela_zonas_rep(k))
        rep_emp.append(_tabela_empresas_rep(k))
        rep_comb.append(_tabela_comboios_rep(k))
        rep_dmes.append(_tabela_demanda_rep(k, "por_mes"))
        rep_dprod.append(_tabela_demanda_rep(k, "por_produto"))
        rep_oa.append(_tabela_obras_arte_rep(k))
        rep_mecl.append(_tabela_mensal_eclusas_rep(k))
        rep_mterm.append(_tabela_mensal_terminais_rep(k))

        if tem_aq_extra:
            k_aq = ctx.kpis(aquecimento_s=aquecimento_extra_s)
            aq_mets.append(extrair_metricas_replicacao(k_aq))
            aq_est.append(_tabela_estruturas_rep(k_aq))
            aq_term.append(_tabela_terminais_rep(k_aq))

        if progresso:
            print(f"  [{rotulo_progresso} {i + 1}/{n_replicacoes} | semente={s}] "
                  f"{met['tempo_total_dias']:.1f} dias | {met['total_eclusagens']:.0f} eclusagens | "
                  f"fila={met['fila_total_h']:.1f} h", flush=True)

    chaves = [k for k in replicacoes[0] if k not in ("replicacao", "semente")]
    estatisticas = {k: resumo_estatistico([r[k] for r in replicacoes]) for k in chaves}
    secoes_mc = {
        "estruturas": _agregar_entidades_mc(rep_est, "estrutura_id", ("nome", "tipo")),
        "terminais": _agregar_entidades_mc(rep_term, "estrutura_id", ("nome",)),
        "zonas_criticas": _agregar_entidades_mc(rep_zc, "zona_id"),
        "empresas": _agregar_entidades_mc(rep_emp, "empresa"),
        "comboios": _agregar_entidades_mc(rep_comb, "comboio_id", ("empresa",)),
        "demanda_mes": _agregar_entidades_mc(rep_dmes, "mes"),
        "demanda_produto": _agregar_entidades_mc(rep_dprod, "produto"),
        "obras_arte": _agregar_entidades_mc(rep_oa, "categoria"),
        "mensal_eclusas": _agregar_entidades_mc(rep_mecl, "chave", ("estrutura_id", "nome", "mes_nome")),
        "mensal_terminais": _agregar_entidades_mc(rep_mterm, "chave", ("estrutura_id", "nome", "berco", "mes_nome")),
    }
    saida = {
        "n_replicacoes": n_replicacoes,
        "estocastico": bool(estocastico),
        "coordenacao": coord_eff,
        "sementes": sementes,
        "metadados": _metadados_rodada(entrada, n_replicacoes, s0, sementes, estocastico, coord_eff,
                                       until_s, bissexto, aquecimento_extra_s),
        "replicacoes": replicacoes,
        "estatisticas": estatisticas,
        "secoes_mc": secoes_mc,
        "_est_por_rep": rep_est,
    }
    if tem_aq_extra:
        saida["pos_aquecimento"] = {
            "aquecimento_dias": aquecimento_extra_s / 86400.0,
            "estatisticas": {k: resumo_estatistico([r[k] for r in aq_mets]) for k in aq_mets[0]},
            "estruturas": _agregar_entidades_mc(aq_est, "estrutura_id", ("nome", "tipo")),
            "terminais": _agregar_entidades_mc(aq_term, "estrutura_id", ("nome",)),
        }
    return saida


def comparar_ab_replicacoes(
    grafo: "Grafo",
    entrada: "Entrada",
    n_replicacoes: int = 10,
    semente_inicial: Optional[int] = None,
    estocastico: bool = True,
    until_s: Optional[float] = None,
    bissexto: bool = False,
    aquecimento_extra_s: Optional[float] = None,
    progresso: bool = False,
) -> dict:
    """Compara SEM e COM coordenação em `n_replicacoes` usando Números Aleatórios Comuns (mesmas sementes).

    Retorna os resultados completos dos cenários, diferenças pareadas `SEM_i - COM_i`, deltas por estrutura,
    metadados de replicabilidade e os ICs 95%.
    """
    sem = rodar_replicacoes(grafo, entrada, n_replicacoes=n_replicacoes, semente_inicial=semente_inicial,
                            coordenacao=False, estocastico=estocastico, until_s=until_s, bissexto=bissexto,
                            aquecimento_extra_s=aquecimento_extra_s, progresso=progresso, rotulo_progresso="SEM")
    com = rodar_replicacoes(grafo, entrada, n_replicacoes=n_replicacoes, semente_inicial=semente_inicial,
                            coordenacao=True, estocastico=estocastico, until_s=until_s, bissexto=bissexto,
                            aquecimento_extra_s=aquecimento_extra_s, progresso=progresso, rotulo_progresso="COM")

    pareadas: list[dict[str, float]] = []
    delta_est_rep: list[dict[str, dict]] = []
    for i, (r0, r1) in enumerate(zip(sem["replicacoes"], com["replicacoes"])):
        pareadas.append({
            "replicacao": r0["replicacao"],
            "semente": r0["semente"],
            "tempo_total_economizado_h": r0["tempo_total_h"] - r1["tempo_total_h"],
            "tempo_total_economizado_dias": r0["tempo_total_dias"] - r1["tempo_total_dias"],
            "tempo_ciclo_economizado_h": r0["tempo_ciclo_medio_h"] - r1["tempo_ciclo_medio_h"],
            "eclusagens_economizadas": r0["total_eclusagens"] - r1["total_eclusagens"],
            "eclusagens_vazias_economizadas": r0["total_eclusagens_vazias"] - r1["total_eclusagens_vazias"],
            "travessias_economizadas": r0["total_travessias"] - r1["total_travessias"],
            "desmembramentos_economizados": r0["total_desmembramentos"] - r1["total_desmembramentos"],
            "reposicionamentos_economizados": r0["total_reposicionamentos"] - r1["total_reposicionamentos"],
            "fila_eclusas_economizada_h": r0["fila_eclusas_h"] - r1["fila_eclusas_h"],
            "fila_travessias_economizada_h": r0["fila_travessias_h"] - r1["fila_travessias_h"],
            "fila_estruturas_economizada_h": r0["fila_estruturas_h"] - r1["fila_estruturas_h"],
            "fila_terminais_economizada_h": r0["fila_terminais_h"] - r1["fila_terminais_h"],
            "fila_total_economizada_h": r0["fila_total_h"] - r1["fila_total_h"],
            "n_pareamentos": r1["n_pareamentos"],
            "passagens_economizadas": r1["passagens_economizadas"],
        })
        e0, e1 = sem["_est_por_rep"][i], com["_est_por_rep"][i]
        d_rep: dict[str, dict] = {}
        for eid in sorted(set(e0) | set(e1)):
            a, b = e0.get(eid, {}), e1.get(eid, {})
            d_rep[eid] = {
                "nome": b.get("nome") or a.get("nome") or eid,
                "tipo": b.get("tipo") or a.get("tipo") or "",
                "eclusagens_economizadas": a.get("eclusagens", 0.0) - b.get("eclusagens", 0.0),
                "eclusagens_vazias_economizadas": a.get("eclusagens_vazias", 0.0) - b.get("eclusagens_vazias", 0.0),
                "travessias_economizadas": a.get("travessias", 0.0) - b.get("travessias", 0.0),
                "fila_economizada_h": a.get("espera_fila_total_h", 0.0) - b.get("espera_fila_total_h", 0.0),
                "tempo_ocupado_economizado_h": a.get("tempo_ocupado_h", 0.0) - b.get("tempo_ocupado_h", 0.0),
                "pareamentos_com": b.get("pareamentos", 0.0),
            }
        delta_est_rep.append(d_rep)

    chaves = [k for k in pareadas[0] if k not in ("replicacao", "semente")]
    est_delta = {k: resumo_estatistico([p[k] for p in pareadas]) for k in chaves}
    meta = dict(com["metadados"])
    meta["coordenacao_ativa"] = "A/B (SEM vs COM, sementes pareadas)"
    return {
        "n_replicacoes": n_replicacoes,
        "sementes": sem["sementes"],
        "metadados": meta,
        "sem_coordenacao": sem,
        "com_coordenacao": com,
        "diferencas_pareadas": pareadas,
        "estatisticas_delta": est_delta,
        "delta_estruturas": _agregar_entidades_mc(delta_est_rep, "estrutura_id", ("nome", "tipo")),
    }


def _df_stats(stats: dict):
    import pandas as pd
    return pd.DataFrame([{"metrica": m, **st} for m, st in stats.items()])


def _add_secoes_mc(dfs: dict, cen: dict, sufixo: str = "") -> None:
    import pandas as pd
    sec = cen.get("secoes_mc", {})
    pares = (
        ("estruturas", f"estruturas{sufixo}"),
        ("terminais", f"terminais{sufixo}"),
        ("zonas_criticas", f"zonas{sufixo}"),
        ("empresas", f"empresas{sufixo}"),
        ("comboios", f"comboios{sufixo}"),
        ("demanda_mes", f"demanda_mes{sufixo}"),
        ("demanda_produto", "demanda_produto" if sufixo == "_sem" else None),
        ("obras_arte", f"obras_arte{sufixo}"),
        ("mensal_eclusas", f"mensal_eclusas{sufixo}"),
        ("mensal_terminais", f"mensal_terminais{sufixo}"),
    )
    for k_sec, aba in pares:
        if aba and sec.get(k_sec):
            dfs[aba] = pd.DataFrame(sec[k_sec])
    aq = cen.get("pos_aquecimento")
    if aq:
        dfs[f"regime_geral{sufixo}"] = _df_stats(aq["estatisticas"])
        if aq.get("estruturas"):
            dfs[f"regime_estruturas{sufixo}"] = pd.DataFrame(aq["estruturas"])
        if aq.get("terminais"):
            dfs[f"regime_terminais{sufixo}"] = pd.DataFrame(aq["terminais"])


def replicacoes_para_dataframes(res: dict) -> dict:
    """Converte o resultado de `rodar_replicacoes` ou `comparar_ab_replicacoes` em `DataFrame`s completos para análise/Excel."""
    import pandas as pd

    dfs: dict = {}
    if res.get("metadados"):
        dfs["metadados"] = pd.DataFrame([{"parametro": k, "valor": v} for k, v in res["metadados"].items()])

    if "sem_coordenacao" in res and "com_coordenacao" in res:
        dfs["estatisticas_sem"] = _df_stats(res["sem_coordenacao"]["estatisticas"])
        dfs["estatisticas_com"] = _df_stats(res["com_coordenacao"]["estatisticas"])
        dfs["estatisticas_delta"] = _df_stats(res["estatisticas_delta"])
        dfs["replicacoes_sem"] = pd.DataFrame(res["sem_coordenacao"]["replicacoes"])
        dfs["replicacoes_com"] = pd.DataFrame(res["com_coordenacao"]["replicacoes"])
        dfs["diferencas_pareadas"] = pd.DataFrame(res["diferencas_pareadas"])
        if res.get("delta_estruturas"):
            dfs["delta_estruturas"] = pd.DataFrame(res["delta_estruturas"])
        _add_secoes_mc(dfs, res["sem_coordenacao"], "_sem")
        _add_secoes_mc(dfs, res["com_coordenacao"], "_com")
        return dfs

    dfs["estatisticas"] = _df_stats(res["estatisticas"])
    dfs["replicacoes"] = pd.DataFrame(res["replicacoes"])
    _add_secoes_mc(dfs, res, "")
    return dfs


def exportar_replicacoes_xlsx(res: dict, caminho: str) -> None:
    """Exporta todas as tabelas estatísticas, seções de KPIs e rodadas individuais das replicações para Excel `.xlsx`."""
    import pandas as pd

    dfs = replicacoes_para_dataframes(res)
    Path(caminho).parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(caminho) as w:
        for aba, df in dfs.items():
            df.to_excel(w, sheet_name=aba[:31], index=False)
