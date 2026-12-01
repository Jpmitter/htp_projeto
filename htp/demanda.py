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
import unicodedata
from typing import TYPE_CHECKING, Optional

from openpyxl import load_workbook
import simpy

from .frota import Comboio
from .modelos import TipoSegmento
from .terminal import GeometriaTerminal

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
    """Controla a liberação mensal de demanda e o despacho de viagens cíclicas em fluxo contínuo."""

    def __init__(self, env: simpy.Environment, demandas: list[ItemDemanda], bissexto: bool = False):
        self.env = env
        self.bissexto = bissexto
        ativos = [d for d in demandas if d.volume_t > 0]
        self.mes_inicial = min((d.mes for d in ativos), default=1)
        self.mes_final = max((d.mes for d in ativos), default=self.mes_inicial)
        self.horizonte_nominal_s = duracao_horizonte_meses_s(self.mes_inicial, self.mes_final, bissexto)
        self.lotes: list[_LoteDemanda] = [
            _LoteDemanda(item=d, t_liberacao_s=segundos_inicio_mes(d.mes, self.mes_inicial, bissexto), saldo_t=d.volume_t)
            for d in sorted(ativos, key=lambda x: (x.mes, x.empresa or "", x.produto))
        ]
        self._esperando: list[simpy.Event] = []
        self._seq_viagem = 0
        # Agenda notificações automáticas na virada de cada mês futuro para acordar comboios ociosos
        for t_mes in sorted({l.t_liberacao_s for l in self.lotes if l.t_liberacao_s > 0}):
            env.process(self._agendar_mes(t_mes))

    def _agendar_mes(self, t_mes: float):
        yield self.env.timeout(t_mes)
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

    def ha_demanda_futura(self, comboio: Comboio) -> bool:
        """True se ainda existe algum saldo pendente (atual ou futuro) compatível com `comboio`."""
        return any(l.saldo_t > 1e-6 and self._compativel(l, comboio) for l in self.lotes)

    def reservar_lote(self, comboio: Comboio) -> Optional[tuple[_LoteDemanda, float, str, bool]]:
        """Reserva até `comboio.capacidade_t` do lote mais antigo já liberado compatível com `comboio`.

        Devolve `(lote, carga_t, viagem_id, parcial)` ou `None` se não há lote liberado agora.
        """
        agora = self.env.now
        candidatos = [l for l in self.lotes
                      if l.saldo_t > 1e-6 and l.t_liberacao_s <= agora + 1e-9 and self._compativel(l, comboio)]
        if not candidatos:
            return None
        # Prioriza o mês mais antigo ainda em aberto (FIFO mensal), mantendo o mesmo produto até esgotá-lo
        lote = candidatos[0]
        cap = comboio.capacidade_t
        carga_t = min(cap, lote.saldo_t)
        parcial = carga_t < cap - 1e-6
        lote.saldo_t = max(0.0, lote.saldo_t - carga_t)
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

    while despachante.ha_demanda_futura(comboio):
        reserva = despachante.reservar_lote(comboio)
        if reserva is None:
            # Ainda há demanda em meses futuros: dorme até a próxima virada de mês
            yield despachante.esperar_nova_demanda()
            continue
        lote, carga_t, vid, parcial = reserva
        item = lote.item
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

        # Volta vazia com as mesmas `n_barcacas` até a origem para reacoplar o comboio completo
        sub.definir_viagem(origem=item.destino, destino=item.origem, produto=None)
        rota_volta = ctx.roteador.rota(item.destino, item.origem, sub, carregado=False)
        ctx.log.registrar(env.now, sub, "inicio_volta", item.destino, viagem_id=vid, mes=item.mes,
                          origem=item.destino, destino=item.origem, carregado=False,
                          parcial=parcial, n_barcacas=n_barcacas, extensao_rota_m=rota_volta.extensao_m)
        yield from executar_rota(env, sub, rota_volta, ctx, carregado=False)

        comboio.posicao_no = sub.posicao_no
        comboio.esvaziar()
        comboio.viagens_concluidas += 1
        ctx.log.registrar(env.now, comboio, "fim_viagem", comboio.posicao_no or item.origem, viagem_id=vid,
                          mes=item.mes, tonelagem_t=comboio.tonelagem_t, carregado=comboio.carregado,
                          viagens_concluidas=comboio.viagens_concluidas, parcial=parcial, n_barcacas=n_barcacas)
