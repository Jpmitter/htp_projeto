"""Demanda mensal por rota/produto em fluxo contínuo e viagens parciais.

Regras operacionais definidas com o usuário:
- A demanda é informada por mês (`mes = 1..12`), `origem`, `destino`, `produto`, `volume_t` e
  `empresa` (opcional — quando preenchida, apenas comboios daquela empresa atendem aquele lote;
  quando vazia, qualquer comboio livre na rota atende).
- O relógio da simulação (`t = 0`) começa no **primeiro mês com demanda** (ex.: em 2025, mês 2 =
  fevereiro, pois janeiro teve eclusas fechadas para manutenção), usando os dias reais de cada mês
  (`28/29, 31, 30, 31, ...`) em **fluxo contínuo**: um comboio que cruza a virada do mês conclui
  seu ciclo normalmente e, ao voltar à origem, já pega a próxima carga disponível.
- Cada comboio leva **um único produto por viagem** (nunca mistura produtos no mesmo comboio).
- **Viagem parcial (`saldo_t < capacidade_t`):** usa o menor número de barcaças necessário para
  cobrir `saldo_t` (`1x1` para 1 barcaça, `1x2` para 2 barcaças passando inteira nas eclusas e
  pontes, `2+1` para 3, `2x2` para 4), carrega apenas `saldo_t` distribuído equilibradamente entre
  essas barcaças e retorna vazio com elas até a origem.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import random
import unicodedata
from typing import TYPE_CHECKING, Optional

from openpyxl import load_workbook
import simpy

from .frota import Comboio
from .modelos import TipoSegmento
from .parametros import OPCOES_MODO_DESPACHO
from .terminal import GeometriaTerminal

LOTE_POISSON_PADRAO_T = 6000.0

if TYPE_CHECKING:
    from .simulacao import Contexto

DIAS_POR_MES = {1: 31, 2: 28, 3: 31, 4: 30, 5: 31, 6: 30, 7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31}

MESES_PT = {
    "janeiro": 1, "fevereiro": 2, "marco": 3, "abril": 4, "maio": 5, "junho": 6,
    "julho": 7, "agosto": 8, "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12,
}


def _norm(s) -> str:
    s = unicodedata.normalize("NFKD", str(s).strip().lower())
    return "".join(c for c in s if not unicodedata.combining(c))


def dias_do_mes(mes: int, bissexto: bool = False) -> int:
    """Quantidade de dias do mês `1..12`."""
    if mes == 2 and bissexto:
        return 29
    return DIAS_POR_MES[mes]


def segundos_inicio_mes(mes: int, mes_inicial: int, bissexto: bool = False) -> float:
    """Instante em segundos (relativo a `mes_inicial` em `t = 0`) em que o mês `mes` começa."""
    if mes <= mes_inicial:
        return 0.0
    return sum(dias_do_mes(m, bissexto) for m in range(mes_inicial, mes)) * 86400.0


def duracao_horizonte_meses_s(mes_inicial: int, mes_final: int, bissexto: bool = False) -> float:
    """Duração total em segundos do intervalo inclusivo `[mes_inicial, mes_final]`."""
    return sum(dias_do_mes(m, bissexto) for m in range(mes_inicial, mes_final + 1)) * 86400.0


@dataclass
class ItemDemanda:
    """Uma linha validada da aba `Demanda`, já com nós de origem/destino resolvidos no grafo."""
    mes: int
    origem: str                    # nó resolvido (ex.: 'PT40')
    destino: str                   # nó resolvido (ex.: 'PT12')
    origem_texto: str
    destino_texto: str
    produto: str
    volume_t: float
    empresa: Optional[str] = None  # se preenchida, exclusiva dessa empresa; se None, qualquer empresa atende


@dataclass
class _LoteDemanda:
    """Estado mutável de um `ItemDemanda` durante a simulação."""
    item: ItemDemanda
    t_liberacao_s: float
    saldo_t: float
    entregue_t: float = 0.0
    viagens_cheias: int = 0
    viagens_parciais: int = 0
    estoque_disponivel_t: float = 0.0
    parcelas_pendentes: list[tuple[float, float]] = field(default_factory=list)


def _gerar_parcelas_lote(
    item: ItemDemanda,
    mes_inicial: int,
    bissexto: bool,
    modo_despacho: str,
    rng_dem: random.Random,
    lote_poisson_t: float = LOTE_POISSON_PADRAO_T,
) -> list[tuple[float, float]]:
    """Gera a lista ordenada `(t_chegada_s, volume_parcela_t)` de um `ItemDemanda` conforme `modo_despacho`.

    Garante conservação exata da massa mensal (`sum(v) == item.volume_t`) nos 4 modos:
    - `mensal_lote`: 1 única parcela integral às 00:00 do dia 1º do mês;
    - `semanal`: 4 parcelas semanais nos dias 0, 7, 14 e 21 do mês (pesos proporcionais aos dias: 7, 7, 7, dias-21);
    - `diario`: `dias` parcelas diárias às 00:00 de cada dia do mês (fechando resíduo no último dia);
    - `estocastico_poisson`: chegadas de lotes (`lote_poisson_t`, padrão 6.000 t) via estatísticas de ordem de um
      processo de Poisson homogêneo na taxa média mensal, com eventual resíduo fechado no último dia do mês.
    """
    vol = float(item.volume_t)
    t_ini = segundos_inicio_mes(item.mes, mes_inicial, bissexto)
    dias = dias_do_mes(item.mes, bissexto)
    if modo_despacho == "mensal_lote":
        return [(t_ini, vol)]

    if modo_despacho == "semanal":
        pesos = (7, 7, 7, dias - 21)
        offsets_d = (0, 7, 14, 21)
        parcelas: list[tuple[float, float]] = []
        acum = 0.0
        for idx, (off, p) in enumerate(zip(offsets_d, pesos)):
            if idx < 3:
                parte = round(vol * (p / dias), 6)
                acum += parte
            else:
                parte = max(0.0, vol - acum)
            if parte > 0.0:
                parcelas.append((t_ini + off * 86400.0, parte))
        return parcelas or [(t_ini, vol)]

    if modo_despacho == "diario":
        parcelas = []
        acum = 0.0
        for d in range(dias):
            if d < dias - 1:
                parte = round(vol / dias, 6)
                acum += parte
            else:
                parte = max(0.0, vol - acum)
            if parte > 0.0:
                parcelas.append((t_ini + d * 86400.0, parte))
        return parcelas or [(t_ini, vol)]

    if modo_despacho == "estocastico_poisson":
        t_fim = t_ini + dias * 86400.0
        n_cheios = int(vol // lote_poisson_t)
        residuo = max(0.0, vol - n_cheios * lote_poisson_t)
        ts = sorted(rng_dem.uniform(t_ini, t_fim) for _ in range(n_cheios))
        parcelas = [(t, lote_poisson_t) for t in ts]
        if residuo > 1e-6:
            t_res = max(ts[-1], t_ini + (dias - 1) * 86400.0) if ts else rng_dem.uniform(t_ini, t_fim)
            parcelas.append((t_res, residuo))
        parcelas.sort(key=lambda x: x[0])
        return parcelas or [(t_ini, vol)]

    raise ValueError(f"modo_despacho inválido: {modo_despacho!r} (esperado um de {OPCOES_MODO_DESPACHO})")


# ------------------------------------------------------------------------------------------ importador dos arquivos oficiais
def ler_demanda_hidrovia_xlsx(caminho_xlsx: str,
                              produtos: tuple[str, ...] = ("Soja", "Farelo de soja", "Milho"),
                              incluir_zeros: bool = False) -> list[tuple[int, str, float]]:
    """Lê um arquivo oficial `Demanda/CARGA-HIDROVIA-TIETE-*.xlsx` (2019–2026) e devolve
    uma lista de `(mes, produto, volume_t)` filtrada pelos `produtos` desejados."""
    wb = load_workbook(caminho_xlsx, data_only=True)
    ws = wb[wb.sheetnames[0]]
    prods_norm = {_norm(p): p for p in produtos}

    # Localiza a linha de cabeçalho contendo o nome de algum produto alvo
    linha_cab = None
    col_prod: dict[int, str] = {}
    for r_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
        achados = {}
        for c_idx, val in enumerate(row):
            if val is not None and _norm(val) in prods_norm:
                achados[c_idx] = prods_norm[_norm(val)]
        if achados:
            linha_cab = r_idx
            col_prod = achados
            break
    if linha_cab is None:
        raise ValueError(f"Não encontrei cabeçalho de produtos ({produtos}) em {caminho_xlsx}")

    saida: list[tuple[int, str, float]] = []
    for row in ws.iter_rows(min_row=linha_cab + 1, values_only=True):
        if not row or row[0] is None:
            continue
        mes = MESES_PT.get(_norm(row[0]))
        if mes is None:
            continue
        for c_idx, prod in sorted(col_prod.items()):
            raw = row[c_idx] if c_idx < len(row) else None
            vol = 0.0 if raw in (None, "") else float(raw)
            if vol > 0.0 or incluir_zeros:
                saida.append((mes, prod, round(vol, 4)))
    return saida


def montar_linhas_demanda_por_tonelagem(
    dados_mensais: list[tuple[int, str, float]],
    rotas_por_empresa: dict[str, tuple[str, str]],
    pesos_por_empresa: dict[str, float],
) -> list[dict]:
    """Rateia `dados_mensais` `(mes, produto, volume_t)` proporcionalmente à tonelagem (`pesos_por_empresa`)
    e monta linhas prontas para gravar na aba `Demanda` da planilha de entrada."""
    total_peso = sum(pesos_por_empresa.values())
    if total_peso <= 0:
        raise ValueError("Soma dos pesos por empresa deve ser > 0")
    empresas = list(pesos_por_empresa.keys())
    linhas: list[dict] = []
    for mes, prod, vol in dados_mensais:
        if vol <= 0:
            continue
        alocado = 0.0
        for idx, emp in enumerate(empresas):
            orig, dest = rotas_por_empresa[emp]
            if idx < len(empresas) - 1:
                parte = round(vol * (pesos_por_empresa[emp] / total_peso), 2)
                alocado += parte
            else:
                # Garante que a soma das partes fecha exatamente com `vol` (sem erro de arredondamento)
                parte = round(vol - alocado, 2)
            if parte > 0:
                linhas.append({
                    "mes": mes,
                    "origem": orig,
                    "destino": dest,
                    "produto": prod,
                    "volume_t": parte,
                    "empresa": emp,
                    "observacao": f"rateio por tonelagem ({pesos_por_empresa[emp] / total_peso:.1%})",
                })
    return linhas


# ------------------------------------------------------------------------------------------ despachante em fluxo contínuo
class DespachanteDemanda:
    """Controla a liberação de demanda (`mensal_lote`, `semanal`, `diario`, `estocastico_poisson`) e o despacho contínuo."""

    def __init__(
        self,
        env: simpy.Environment,
        demandas: list[ItemDemanda],
        bissexto: bool = False,
        modo_despacho: str = "mensal_lote",
        semente: int = 1,
        lote_poisson_t: float = LOTE_POISSON_PADRAO_T,
    ):
        if modo_despacho not in OPCOES_MODO_DESPACHO:
            raise ValueError(f"modo_despacho inválido: {modo_despacho!r} (opções: {OPCOES_MODO_DESPACHO})")
        self.env = env
        self.bissexto = bissexto
        self.modo_despacho = modo_despacho
        self.semente = int(semente)
        # Sub-gerador dedicado (isolado de `ctx.rng` para preservar Números Aleatórios Comuns — CRN)
        rng_dem = random.Random((self.semente * 1_000_003) + 17)
        ativos = [d for d in demandas if d.volume_t > 0]
        self.mes_inicial = min((d.mes for d in ativos), default=1)
        self.mes_final = max((d.mes for d in ativos), default=self.mes_inicial)
        self.horizonte_nominal_s = duracao_horizonte_meses_s(self.mes_inicial, self.mes_final, bissexto)
        self.lotes: list[_LoteDemanda] = []
        instantes_futuros: set[float] = set()
        for d in sorted(ativos, key=lambda x: (x.mes, x.empresa or "", x.produto)):
            t0_mes = segundos_inicio_mes(d.mes, self.mes_inicial, bissexto)
            parcelas = _gerar_parcelas_lote(d, self.mes_inicial, bissexto, modo_despacho, rng_dem, lote_poisson_t)
            est_ini = sum(v for t_p, v in parcelas if t_p <= 1e-9)
            pend = [(t_p, v) for t_p, v in parcelas if t_p > 1e-9]
            for t_p, _ in pend:
                instantes_futuros.add(t_p)
            self.lotes.append(_LoteDemanda(
                item=d, t_liberacao_s=t0_mes, saldo_t=d.volume_t,
                estoque_disponivel_t=est_ini, parcelas_pendentes=pend,
            ))
        self._esperando: list[simpy.Event] = []
        self._seq_viagem = 0
        # Agenda notificações automáticas em cada chegada futura de parcela para acordar comboios ociosos
        for t_ev in sorted(instantes_futuros):
            env.process(self._agendar_parcela(t_ev))

    def _liberar_ate(self, agora: float) -> None:
        """Transfere para `estoque_disponivel_t` todas as parcelas cujo horário `t_p <= agora` já chegou."""
        for l in self.lotes:
            while l.parcelas_pendentes and l.parcelas_pendentes[0][0] <= agora + 1e-9:
                _, v = l.parcelas_pendentes.pop(0)
                l.estoque_disponivel_t += v

    def _agendar_parcela(self, t_ev: float):
        atraso = max(0.0, t_ev - self.env.now)
        if atraso > 0.0:
            yield self.env.timeout(atraso)
        self._liberar_ate(self.env.now)
        self._notificar()

    def _notificar(self) -> None:
        eventos, self._esperando = self._esperando, []
        for ev in eventos:
            if not ev.triggered:
                ev.succeed()

    def esperar_nova_demanda(self) -> simpy.Event:
        ev = self.env.event()
        self._esperando.append(ev)
        return ev

    def _compativel(self, lote: _LoteDemanda, comboio: Comboio) -> bool:
        return lote.item.empresa is None or lote.item.empresa == comboio.empresa

    def ha_demanda_futura(self, comboio: Comboio, origem: Optional[str] = None) -> bool:
        """True se ainda existe algum saldo pendente (em estoque ou a chegar) compatível com `comboio`."""
        return any(
            l.saldo_t > 1e-6 and self._compativel(l, comboio) and (origem is None or l.item.origem == origem)
            for l in self.lotes
        )

    def reservar_lote(
        self,
        comboio: Comboio,
        origem: Optional[str] = None,
        destino: Optional[str] = None,
        capacidade_max_t: Optional[float] = None,
    ) -> Optional[tuple[_LoteDemanda, float, str, bool]]:
        """Reserva até `cap` do lote mais antigo elegível compatível com `comboio`.

        Regra de liberação (C1):
        - Libera viagem CHEIA (`carga_t = cap`) assim que `estoque_disponivel_t >= cap`;
        - Libera viagem PARCIAL residual (`0 < estoque_disponivel_t < cap`) apenas quando todas as parcelas
          daquele item mensal já chegaram ao terminal (`len(l.parcelas_pendentes) == 0`).
        """
        agora = self.env.now
        self._liberar_ate(agora)
        cap = comboio.capacidade_t if capacidade_max_t is None else float(capacidade_max_t)
        candidatos = [
            l for l in self.lotes
            if self._compativel(l, comboio)
            and (origem is None or l.item.origem == origem)
            and (destino is None or l.item.destino == destino)
            and (
                l.estoque_disponivel_t >= cap - 1e-6
                or (not l.parcelas_pendentes and l.estoque_disponivel_t > 1e-6)
            )
        ]
        if not candidatos:
            return None
        # Prioriza o mês mais antigo ainda em aberto (FIFO mensal), mantendo o mesmo produto até esgotá-lo
        lote = candidatos[0]
        carga_t = min(cap, lote.estoque_disponivel_t)
        parcial = carga_t < cap - 1e-6
        lote.estoque_disponivel_t = max(0.0, lote.estoque_disponivel_t - carga_t)
        pend_t = sum(v for _, v in lote.parcelas_pendentes)
        lote.saldo_t = max(0.0, lote.estoque_disponivel_t + pend_t)
        if parcial:
            lote.viagens_parciais += 1
        else:
            lote.viagens_cheias += 1
        self._seq_viagem += 1
        vid = f"M{lote.item.mes:02d}_{comboio.id}_{self._seq_viagem}"
        return lote, carga_t, vid, parcial

    def registrar_entrega(self, lote: _LoteDemanda, tonelagem_t: float) -> None:
        lote.entregue_t += tonelagem_t

    def resumo(self) -> dict:
        """Consolida atendimento da demanda por total, mês, empresa e produto."""
        plan = sum(l.item.volume_t for l in self.lotes)
        atend = sum(l.entregue_t for l in self.lotes)
        res = sum(l.saldo_t for l in self.lotes)
        por_mes: dict[int, dict] = {}
        por_empresa: dict[str, dict] = {}
        por_produto: dict[str, dict] = {}
        for l in self.lotes:
            for mapa, chave in ((por_mes, l.item.mes),
                                (por_empresa, l.item.empresa or "Compartilhada"),
                                (por_produto, l.item.produto)):
                d = mapa.setdefault(chave, {"planejado_t": 0.0, "entregue_t": 0.0, "saldo_t": 0.0,
                                            "viagens_cheias": 0, "viagens_parciais": 0})
                d["planejado_t"] += l.item.volume_t
                d["entregue_t"] += l.entregue_t
                d["saldo_t"] += l.saldo_t
                d["viagens_cheias"] += l.viagens_cheias
                d["viagens_parciais"] += l.viagens_parciais
        return {
            "modo_despacho": self.modo_despacho,
            "mes_inicial": self.mes_inicial,
            "mes_final": self.mes_final,
            "horizonte_nominal_s": self.horizonte_nominal_s,
            "volume_planejado_t": plan,
            "volume_entregue_t": atend,
            "saldo_restante_t": res,
            "pct_entregue": (atend / plan) if plan > 0 else 1.0,
            "viagens_cheias": sum(l.viagens_cheias for l in self.lotes),
            "viagens_parciais": sum(l.viagens_parciais for l in self.lotes),
            "por_mes": por_mes,
            "por_empresa": por_empresa,
            "por_produto": por_produto,
        }


def calcular_atrasos_iniciais_s(
    ctx: "Contexto",
    comboios: dict[str, Comboio],
    despachante: DespachanteDemanda,
) -> dict[str, float]:
    """Calcula atrasos iniciais em `t = 0` escalonados ao longo de 1 ciclo por terminal de origem.

    Evita que toda a frota seja despachada no mesmo segundo inicial (`t = 0`), eliminando a fila
    artificial de criação simultânea no terminal de carregamento, preservando `0.0` quando há apenas
    1 comboio na origem.
    """
    from .previsao import tempo_estrutural_segmento_s

    atrasos: dict[str, float] = {}
    grupos: dict[str, list[tuple[int, Comboio, _LoteDemanda]]] = {}
    for idx_orig, c in enumerate(comboios.values()):
        lote0 = next((l for l in despachante.lotes if despachante._compativel(l, c)), None)
        if lote0 is None:
            atrasos[c.id] = 0.0
        else:
            grupos.setdefault(lote0.item.origem, []).append((idx_orig, c, lote0))

    cache_rotas: dict[tuple[str, str, float, float, float], tuple[float, float]] = {}
    for _, lista in grupos.items():
        k = len(lista)
        if k <= 1:
            for _, c, _ in lista:
                atrasos[c.id] = 0.0
            continue

        # Intercala proporcionalmente empresas que compartilham a mesma origem mantendo a ordem intraempresa.
        por_emp: dict[str, list[tuple[int, Comboio, _LoteDemanda]]] = {}
        ord_emp: dict[str, int] = {}
        for item in lista:
            emp = item[1].empresa
            if emp not in ord_emp:
                ord_emp[emp] = len(ord_emp)
            por_emp.setdefault(emp, []).append(item)
        pos_na_emp = {
            c.id: (i_emp / len(itens), ord_emp[emp], idx_orig)
            for emp, itens in por_emp.items()
            for i_emp, (idx_orig, c, _) in enumerate(itens)
        }
        ordenados = sorted(lista, key=lambda item: pos_na_emp[item[1].id])

        tempos: list[tuple[Comboio, float, float]] = []
        for _, c, lote0 in ordenados:
            orig, dest = lote0.item.origem, lote0.item.destino
            dim = c.dimensoes(True)
            chave = (orig, dest, round(dim.comp_m, 3), round(dim.boca_m, 3), round(c.capacidade_t, 3))
            if chave not in cache_rotas:
                ri = ctx.roteador.rota(orig, dest, c, carregado=True)
                rv = ctx.roteador.rota(dest, orig, c, carregado=False)
                t_ciclo = (sum(tempo_estrutural_segmento_s(ctx, c, s, True) for s in ri.segmentos)
                           + sum(tempo_estrutural_segmento_s(ctx, c, s, False) for s in rv.segmentos))
                s0 = ri.segmentos[0]
                if s0.tipo is TipoSegmento.TERMINAL and s0.estrutura_id:
                    nb = GeometriaTerminal(ctx.grafo, s0.estrutura_id).n_bercos
                    t_berco = tempo_estrutural_segmento_s(ctx, c, s0, True) / max(1, nb)
                else:
                    t_berco = 0.0
                cache_rotas[chave] = (t_ciclo, t_berco)
            t_ciclo, t_berco = cache_rotas[chave]
            tempos.append((c, t_ciclo, t_berco))

        passo_ciclo_s = (sum(t_c for _, t_c, _ in tempos) / k) / k
        acum = 0.0
        for c, _, t_berco in tempos:
            atrasos[c.id] = acum
            acum += max(passo_ciclo_s, t_berco + 1.0)

    return atrasos


def executar_ciclo_demanda(env: simpy.Environment, comboio: Comboio, despachante: DespachanteDemanda,
                           ctx: "Contexto", atraso_inicial_s: float = 0.0):
    """Processo contínuo de um comboio orientado pela demanda mensal até zerar os lotes da sua empresa."""
    from .simulacao import executar_rota

    if atraso_inicial_s > 0.0:
        yield env.timeout(atraso_inicial_s)

    # Origem inicial padrão do comboio: terminal de maior volume compatível (evita que o nome alfabético
    # de um produto de retorno torne o destino a base inicial do comboio)
    vol_por_origem: dict[str, float] = {}
    for l in despachante.lotes:
        if despachante._compativel(l, comboio):
            vol_por_origem[l.item.origem] = vol_por_origem.get(l.item.origem, 0.0) + l.item.volume_t
    pos_atual: Optional[str] = max(vol_por_origem, key=vol_por_origem.get) if vol_por_origem else None

    while despachante.ha_demanda_futura(comboio):
        # Prioriza lotes que saem da posição atual; só busca em outra origem quando não há mais demanda futura aqui
        if pos_atual is not None and despachante.ha_demanda_futura(comboio, origem=pos_atual):
            reserva = despachante.reservar_lote(comboio, origem=pos_atual)
            if reserva is None:
                yield despachante.esperar_nova_demanda()
                continue
        else:
            reserva = despachante.reservar_lote(comboio)
            if reserva is None:
                yield despachante.esperar_nova_demanda()
                continue
        lote, carga_t, vid, parcial = reserva
        item = lote.item
        # Se acabou a demanda na origem atual e restou resíduo na outra ponta, reposiciona vazio antes de carregar
        if pos_atual is not None and item.origem != pos_atual:
            comboio.definir_viagem(viagem_id=vid, origem=pos_atual, destino=item.origem, produto=None)
            rota_repos = ctx.roteador.rota(pos_atual, item.origem, comboio, carregado=False)
            yield from executar_rota(env, comboio, rota_repos, ctx, carregado=False)
            pos_atual = item.origem
        # Monta o subcomboio com o menor nº de barcaças que cobre `carga_t` (viagem parcial ou cheia)
        sub, _ = comboio.subcomboio_para_carga(carga_t)
        n_barcacas = len(sub.chatas())
        sub.definir_viagem(viagem_id=vid, origem=item.origem, destino=item.destino, produto=item.produto)
        comboio.definir_viagem(viagem_id=vid, origem=item.origem, destino=item.destino, produto=item.produto)

        rota_ida = ctx.roteador.rota(item.origem, item.destino, sub, carregado=True)
        ctx.log.registrar(env.now, sub, "inicio_viagem", item.origem, viagem_id=vid, mes=item.mes,
                          origem=item.origem, destino=item.destino, carregado=True, volta=True,
                          produto=item.produto, tonelagem_alvo_t=carga_t, parcial=parcial, n_barcacas=n_barcacas,
                          extensao_rota_m=rota_ida.extensao_m)
        yield from executar_rota(env, sub, rota_ida, ctx, carregado=True, tonelagem_alvo_t=carga_t)
        despachante.registrar_entrega(lote, carga_t)

        # Volta até a origem mantendo EXATAMENTE o mesmo `sub` (`n_barcacas`): carrega retorno se houver (C3), senão vazio
        reserva_ret = despachante.reservar_lote(comboio, origem=item.destino, destino=item.origem,
                                                capacidade_max_t=sub.capacidade_t)
        if reserva_ret is not None:
            lote_ret, carga_ret_t, vid_ret, parcial_ret = reserva_ret
            sub.definir_viagem(viagem_id=vid, origem=item.destino, destino=item.origem, produto=lote_ret.item.produto)
            rota_volta = ctx.roteador.rota(item.destino, item.origem, sub, carregado=True)
            ctx.log.registrar(env.now, sub, "inicio_volta", item.destino, viagem_id=vid, mes=item.mes,
                              origem=item.destino, destino=item.origem, carregado=True,
                              produto=lote_ret.item.produto, tonelagem_alvo_t=carga_ret_t,
                              retorno_viagem_id=vid_ret, parcial=parcial, parcial_retorno=parcial_ret,
                              n_barcacas=n_barcacas, extensao_rota_m=rota_volta.extensao_m)
            yield from executar_rota(env, sub, rota_volta, ctx, carregado=True, tonelagem_alvo_t=carga_ret_t)
            despachante.registrar_entrega(lote_ret, carga_ret_t)
        else:
            sub.definir_viagem(origem=item.destino, destino=item.origem, produto=None)
            rota_volta = ctx.roteador.rota(item.destino, item.origem, sub, carregado=False)
            ctx.log.registrar(env.now, sub, "inicio_volta", item.destino, viagem_id=vid, mes=item.mes,
                              origem=item.destino, destino=item.origem, carregado=False,
                              parcial=parcial, n_barcacas=n_barcacas, extensao_rota_m=rota_volta.extensao_m)
            yield from executar_rota(env, sub, rota_volta, ctx, carregado=False)

        pos_atual = item.origem
        comboio.posicao_no = sub.posicao_no
        comboio.esvaziar()
        comboio.viagens_concluidas += 1
        ctx.log.registrar(env.now, comboio, "fim_viagem", comboio.posicao_no or item.origem, viagem_id=vid,
                          mes=item.mes, tonelagem_t=comboio.tonelagem_t, carregado=comboio.carregado,
                          viagens_concluidas=comboio.viagens_concluidas, parcial=parcial, n_barcacas=n_barcacas)
