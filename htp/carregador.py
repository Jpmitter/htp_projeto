"""Carregador do .gpkg v11 -> Grafo (não direcionado).

Fluxo do módulo:
  1. Lê as camadas `trechos` (882 arcos) e `nos_pontos` (540 nós) com GeoPandas.
  2. Converte cada linha em dataclasses imutáveis (`Arco`, `No`, `DadosCamara`) e agrupa em
     `Estruturas` (77) e `ZonaCriticaInfo` (10).
  3. Monta o grafo `NetworkX` (`nx.Graph`).
  4. Resolve sentido de correnteza (`sentido_corrente`) usando:
       (1º) coluna `Sentido_Correnteza` do `.gpkg` v11 (`PMI->PJF`, `PJF->PMI`, `Bidirecional`);
       (2º) fallback por `Dist_origem_km` + aba `Rios` (para estruturas sem `Sentido_Correnteza`, como eclusas).
"""
from __future__ import annotations

import copy
import json
import math
from typing import Any, Optional

import geopandas as gpd
import networkx as nx

from .limites import LimitesArco, construir_limites
from .modelos import (Arco, DadosCamara, Dimensoes, Estrutura, No, TipoSegmento, ZonaCriticaInfo)

CAMADA_TRECHOS = "trechos"
CAMADA_NOS = "nos_pontos"
# Informativo (relatório): arcos com calado permitido abaixo deste valor; NÃO bloqueia rotas.
LIMIAR_CALADO_BAIXO_M = 2.7


class ErroGrafo(Exception):
    """Dado estrutural inconsistente no .gpkg."""


# ----------------------------------------------------------------------------------------------------
# Conversões defensivas (no .gpkg números vêm às vezes como TEXT e vazios como NaN/None/'')
# ----------------------------------------------------------------------------------------------------
def _vazio(v: Any) -> bool:
    """True se o valor lido está ausente (`None`, `NaN` ou string em branco)."""
    if v is None:
        return True
    if isinstance(v, float) and math.isnan(v):
        return True
    return isinstance(v, str) and v.strip() == ""


def _num(v: Any) -> Optional[float]:
    """Converte para `float` (aceita vírgula decimal) ou devolve `None` se vazio/ilegível."""
    if _vazio(v):
        return None
    if isinstance(v, str):
        v = v.strip().replace(",", ".")
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _txt(v: Any) -> Optional[str]:
    """Devolve string limpa ou `None` se vazio."""
    return None if _vazio(v) else str(v).strip()


def _formacoes(v: Any) -> tuple[Dimensoes, ...]:
    """Faz o parse da coluna JSON `Formacoes_Permitidas` em tupla de `Dimensoes`.
    Arcos fora do Apêndice I (v11: R001 e R081) vêm vazios => tupla vazia `()`."""
    if _vazio(v):
        return ()
    try:
        lista = json.loads(v)
    except (TypeError, ValueError):
        return ()
    return tuple(Dimensoes(comp_m=float(d["comp_m"]), boca_m=float(d["boca_m"]), calado_m=_num(d.get("calado_m")))
                 for d in lista)


# ----------------------------------------------------------------------------------------------------
# Construção dos modelos a partir das linhas do GeoDataFrame
# ----------------------------------------------------------------------------------------------------
def _montar_arco(r) -> Arco:
    """Converte uma linha da camada `trechos` em um objeto `Arco` imutável."""
    formacoes = _formacoes(r["Formacoes_Permitidas"])
    comp, boca, calado = _num(r["Comprimento_max_m"]), _num(r["Largura_max_m"]), _num(r["Calado_max_m"])
    if comp is None and formacoes:
        comp = max(f.comp_m for f in formacoes)
    if boca is None and formacoes:
        boca = max(f.boca_m for f in formacoes)
    permite = _num(r["Permite_Cruzamento"])
    base = _txt(r["Base_Normativa"])
    return Arco(
        nome=str(r["Nome"]), pmi=str(r["PMI"]), pjf=str(r["PJF"]), rio_ramal=_txt(r["Rio_Ramal"]),
        extensao_m=_num(r["Extensao_m"]) or 0.0,
        id_regra=_txt(r["ID_Regra_NPCF"]) or "", classe_npcf=_txt(r["Classe_NPCF"]),
        tipo_topologico=_txt(r["Tipo_Topologico"]), base_normativa=base,
        extrapolado=bool(base and base.lower().startswith("extrapolado")),
        formacoes=formacoes, envelope=Dimensoes(comp or 0.0, boca or 0.0, calado),
        vel_max_nos=_num(r["Velocidade_max_nos"]),
        permite_cruzamento=None if permite is None else bool(permite),
        largura_max_subindo_m=_num(r["Largura_max_subindo_m"]),
        largura_limite_canal_m=_num(r["Largura_limite_canal_m"]),
        estrutura_id=_txt(r["Estrutura_id"]), estrutura_nome=_txt(r["Estrutura_Nome"]),
        zona_critica_id=_txt(r["Zona_Critica_ID"]),
        formacao_vedada_cruzamento=_txt(r["Formacao_Vedada_Cruzamento"]), obs=_txt(r["Obs"]),
        sentido_correnteza=_txt(r["Sentido_Correnteza"]) if "Sentido_Correnteza" in r.index else None,
    )


def _montar_camara(r) -> Optional[DadosCamara]:
    """Lê os campos `Ecl_*` de um nó (incluindo `Ecl_Tempo_Enchimento_min` da v11)."""
    idc = _txt(r["Ecl_ID_Camara"])
    if idc is None:
        return None
    return DadosCamara(
        id_camara=idc, nome=_txt(r["Ecl_Camara"]) or idc, rio=_txt(r["Ecl_Rio"]),
        comp_total_m=_num(r["Ecl_Comp_Total_m"]), comp_util_m=_num(r["Ecl_Comp_Util_m"]),
        larg_util_m=_num(r["Ecl_Larg_Util_m"]), calado_max_m=_num(r["Ecl_Calado_Max_m"]),
        altura_mascara_m=_num(r["Ecl_Altura_Mascara_m"]), desnivel_max_m=_num(r["Ecl_Desnivel_Max_m"]),
        nivel_mont_min_m=_num(r["Ecl_Nivel_Mont_Min_m"]), nivel_mont_max_m=_num(r["Ecl_Nivel_Mont_Max_m"]),
        nivel_jus_min_m=_num(r["Ecl_Nivel_Jus_Min_m"]), nivel_jus_max_m=_num(r["Ecl_Nivel_Jus_Max_m"]),
        tempo_enchimento_min=_num(r["Ecl_Tempo_Enchimento_min"]) if "Ecl_Tempo_Enchimento_min" in r.index else None,
    )


def _montar_no(r) -> No:
    """Converte uma linha da camada `nos_pontos` em um objeto `No` imutável."""
    return No(
        nome=str(r["Nome"]), tipo=_txt(r["Tipo"]), referente=_txt(r["Referente"]),
        estrutura_id=_txt(r["Estrutura_id"]), estado=_txt(r["Estado"]),
        dist_origem_km=_num(r["Dist_origem_km"]), tipo_terminal=_txt(r["Tipo_Terminal"]),
        camara=_montar_camara(r), x=float(r.geometry.x), y=float(r.geometry.y), direcao=_txt(r["Direcao"]),
        zona_mj=_txt(r["Zona_MJ"]) if "Zona_MJ" in r.index else None,
    )


# Prioridade de classificação de estrutura quando ela mistura tipos topológicos (ex.: acesso + câmara = eclusa).
_TIPO_POR_TOPOLOGIA = [
    ({"Câmara Eclusa", "Acesso Eclusa"}, TipoSegmento.ECLUSA),
    ({"Transposicao Ponte"}, TipoSegmento.PONTE),
    ({"Canal Artificial"}, TipoSegmento.CANAL),
    ({"Acesso/Manobra Terminal"}, TipoSegmento.TERMINAL),
]


def _tipo_estrutura(arcos: list[Arco], nos: list[No]) -> TipoSegmento:
    """Deduz o `TipoSegmento` de uma estrutura pelos tipos topológicos dos arcos (fallback pelos nós)."""
    topologias = {a.tipo_topologico for a in arcos}
    for conjunto, tipo in _TIPO_POR_TOPOLOGIA:
        if topologias & conjunto:
            return tipo
    if any(n.camara for n in nos):
        return TipoSegmento.ECLUSA
    if any(n.tipo_terminal for n in nos):
        return TipoSegmento.TERMINAL
    return TipoSegmento.NAVEGACAO


def _montar_estruturas(arcos: dict[str, Arco], nos: dict[str, No]) -> dict[str, Estrutura]:
    """Agrupa todos os arcos e nós pelo `estrutura_id`, deduplicando câmaras pelo `id_camara`."""
    ids = sorted({a.estrutura_id for a in arcos.values() if a.estrutura_id}
                 | {n.estrutura_id for n in nos.values() if n.estrutura_id})
    estruturas = {}
    for eid in ids:
        a_est = [a for a in arcos.values() if a.estrutura_id == eid]
        n_est = [n for n in nos.values() if n.estrutura_id == eid]
        nome = next((a.estrutura_nome for a in a_est if a.estrutura_nome), None) \
            or next((n.referente for n in n_est if n.referente), None)
        camaras = {}
        for n in n_est:
            if n.camara:
                camaras.setdefault(n.camara.id_camara, n.camara)
        tipos_term = {n.tipo_terminal for n in n_est if n.tipo_terminal}
        estruturas[eid] = Estrutura(
            id=eid, nome=nome, tipo=_tipo_estrutura(a_est, n_est),
            arcos=tuple(a.nome for a in a_est), nos=tuple(n.nome for n in n_est),
            tipo_terminal=next(iter(tipos_term)) if len(tipos_term) == 1 else None,
            camaras=tuple(camaras.values()),
        )
    return estruturas


def _montar_zonas(arcos: dict[str, Arco]) -> dict[str, ZonaCriticaInfo]:
    """Agrupa arcos que compartilham o mesmo `Zona_Critica_ID` (`ZC01`..`ZC10`)."""
    por_zona: dict[str, list[Arco]] = {}
    for a in arcos.values():
        if a.zona_critica_id:
            por_zona.setdefault(a.zona_critica_id, []).append(a)
    zonas = {}
    for zid in sorted(por_zona):
        lista = por_zona[zid]
        vedadas = {a.formacao_vedada_cruzamento for a in lista if a.formacao_vedada_cruzamento}
        zonas[zid] = ZonaCriticaInfo(
            id=zid, arcos=tuple(a.nome for a in lista), extensao_m=sum(a.extensao_m for a in lista),
            formacao_vedada=next(iter(vedadas)) if len(vedadas) == 1 else None,
        )
    return zonas


# ----------------------------------------------------------------------------------------------------
# Grafo da hidrovia
# ----------------------------------------------------------------------------------------------------
class Grafo:
    """Grafo da hidrovia (não direcionado). Centraliza consultas de topologia, sentido e limites."""

    def __init__(self, g: nx.Graph, arcos: dict[str, Arco], nos: dict[str, No],
                 estruturas: dict[str, Estrutura], zonas_criticas: dict[str, ZonaCriticaInfo],
                 arcos_calado_baixo: frozenset[str], crs: Optional[str], limiar_calado_baixo_m: float):
        self.g = g
        self.arcos = arcos
        self.nos = nos
        self.estruturas = estruturas
        self.zonas_criticas = zonas_criticas
        self.arcos_calado_baixo = arcos_calado_baixo
        self.crs = crs
        self.limiar_calado_baixo_m = limiar_calado_baixo_m
        self.sentido_rios: dict[str, str] = {}      # Fallback da aba `Rios` quando `Sentido_Correnteza` é None
        self.limites_omissos: dict[str, LimitesArco] = {}   # Overrides opcionais da aba `Trechos_Omissos`

    def com_overrides(self, sentido_rios: Optional[dict[str, str]] = None,
                      limites_omissos: Optional[dict[str, LimitesArco]] = None) -> "Grafo":
        """Devolve uma cópia rasa do `Grafo` (compartilhando nós/arcos/nx.Graph) com `sentido_rios` e
        `limites_omissos` isolados, sem mutar o grafo original."""
        novo = copy.copy(self)
        novo.sentido_rios = dict(self.sentido_rios if sentido_rios is None else sentido_rios)
        novo.limites_omissos = dict(self.limites_omissos if limites_omissos is None else limites_omissos)
        return novo

    @classmethod
    def de_gpkg(cls, caminho_gpkg: str, limiar_calado_baixo_m: float = LIMIAR_CALADO_BAIXO_M) -> "Grafo":
        return carregar_grafo(caminho_gpkg, limiar_calado_baixo_m)

    def sentido_corrente(self, arco: str, no_origem: str) -> Optional[str]:
        """Devolve `'descendo'`, `'subindo'` ou `None` ao percorrer `arco` partindo de `no_origem`.

        Ordem de precedência:
          1. Coluna `Sentido_Correnteza` do `.gpkg` v11 (`PMI->PJF`, `PJF->PMI`, `Bidirecional` -> `None`);
          2. Fallback por `Dist_origem_km` + regra da aba `Rios` (para estruturas sem `Sentido_Correnteza`).
        """
        a = self.arcos[arco]
        if no_origem not in (a.pmi, a.pjf):
            return None
        outro = a.pjf if no_origem == a.pmi else a.pmi
        sc = (a.sentido_correnteza or "").strip()
        if sc == "PMI->PJF":
            return "descendo" if no_origem == a.pmi else "subindo"
        if sc == "PJF->PMI":
            return "descendo" if no_origem == a.pjf else "subindo"
        if sc.lower() == "bidirecional":
            return None
        return self.sentido_por_km(no_origem, outro, a.rio_ramal)

    def sentido_por_km(self, no_a: str, no_b: str, rio_ramal: Optional[str]) -> Optional[str]:
        """Fallback de sentido pelo sinal de `Dist_origem_km` + regra da aba `Rios`."""
        regra = self.sentido_rios.get(rio_ramal or "")
        ka, kb = self.nos[no_a].dist_origem_km, self.nos[no_b].dist_origem_km
        if regra not in ("descendo", "subindo") or ka is None or kb is None or abs(kb - ka) < 1e-6:
            return None
        crescente = kb > ka
        if regra == "descendo":
            return "descendo" if crescente else "subindo"
        return "subindo" if crescente else "descendo"

    def sentido_km(self, no_a: str, no_b: str) -> int:
        """`+1` se o km cresce de `no_a` a `no_b`, `-1` se decresce, `0` se indeterminado (cruzamento em zonas)."""
        ka, kb = self.nos[no_a].dist_origem_km, self.nos[no_b].dist_origem_km
        if ka is None or kb is None or abs(kb - ka) < 1e-6:
            return 0
        return 1 if kb > ka else -1

    def limites(self, arco: str, sentido: Optional[str] = None) -> LimitesArco:
        """Limites normativos do arco (aplica override de `Trechos_Omissos` e `Largura_max_subindo_m` se subindo)."""
        return construir_limites(self.arcos[arco], sentido, override=self.limites_omissos.get(arco))

    def segmentar(self, caminho_de_nos: list[str]):
        """Agrupa uma sequência de nós em `Segmento`s operacionais (`htp/rota.py`)."""
        from .rota import segmentar
        return segmentar(self, caminho_de_nos)

    def arco_entre(self, no_a: str, no_b: str) -> Arco:
        """Retorna o `Arco` entre `no_a` e `no_b` (em qualquer ordem)."""
        return self.arcos[self.g.edges[no_a, no_b]["nome"]]

    def arcos_da_estrutura(self, estrutura_id: str) -> list[Arco]:
        return [self.arcos[n] for n in self.estruturas[estrutura_id].arcos]

    def terminais(self) -> dict[str, Estrutura]:
        return {k: e for k, e in self.estruturas.items() if e.tipo is TipoSegmento.TERMINAL and e.tipo_terminal}

    def nos_de_eclusa(self) -> list[No]:
        return [n for n in self.nos.values() if n.camara is not None]


def carregar_grafo(caminho_gpkg: str, limiar_calado_baixo_m: float = LIMIAR_CALADO_BAIXO_M) -> Grafo:
    """Lê as camadas `trechos` e `nos_pontos` do `.gpkg` e devolve o `Grafo` pronto para uso."""
    trechos = gpd.read_file(caminho_gpkg, layer=CAMADA_TRECHOS)
    pontos = gpd.read_file(caminho_gpkg, layer=CAMADA_NOS)

    for rotulo, df in (("trechos", trechos), ("nos_pontos", pontos)):
        dup = df["Nome"][df["Nome"].duplicated()].tolist()
        if dup:
            raise ErroGrafo(f"Nome duplicado em {rotulo}: {dup[:5]}")

    nos = {str(r["Nome"]): _montar_no(r) for _, r in pontos.iterrows()}
    arcos = {str(r["Nome"]): _montar_arco(r) for _, r in trechos.iterrows()}

    inexistentes = sorted({p for a in arcos.values() for p in (a.pmi, a.pjf) if p not in nos})
    if inexistentes:
        raise ErroGrafo(f"Pontas de arco inexistentes em nos_pontos: {inexistentes[:10]}")

    g = nx.Graph()
    g.add_nodes_from(nos)
    for a in arcos.values():
        g.add_edge(a.pmi, a.pjf, nome=a.nome)

    calado_baixo = frozenset(a.nome for a in arcos.values()
                        if a.envelope.calado_m is not None and a.envelope.calado_m < limiar_calado_baixo_m)
    crs = trechos.crs.to_string() if trechos.crs is not None else None
    return Grafo(g, arcos, nos, _montar_estruturas(arcos, nos), _montar_zonas(arcos), calado_baixo, crs,
                 limiar_calado_baixo_m)
