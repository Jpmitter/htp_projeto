"""KPIs, comparação A/B (com vs. sem coordenação) e exportação (DataFrame, CSV e Excel).

Arquitetura desacoplada (etapa 10):
Todas as funções aqui são PURAS sobre `LogEventos` — nenhuma lógica de cálculo de indicadores fica
misturada dentro dos processos SimPy. Isso garante que:
- qualquer indicador pode ser recalculado ou estendido sem re-executar a simulação;
- o próprio `LogEventos` é a única fonte da verdade (auditável linha a linha).

Convenções de unidade:
- Todos os tempos ficam em segundos (`*_s`), acompanhados de horas (`*_h`) nos resumos principais;
- Taxas de utilização ficam na fração `[0, 1]` (ex.: `0.35` = 35% do horizonte simulado);
- Distâncias ficam em km (`*_km`) e cargas em toneladas (`*_t`).
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from .log import LogEventos
    from .simulacao import Contexto


def _tempo_espera_pe_por_estrutura(eventos: list, t_aq: float = 0.0,
                                   t_fim: float = float("inf")) -> dict[str, float]:
    """Soma tempos gastos em pontos de espera por estrutura: amarrações + espera por parceiro.

    Combina três fontes no log:
    1. `amarracao_fila` e `amarracao_desmembramento`: usa `duracao_s`;
    2. `parceiro_nao_veio`: usa `espera_s` (quem esperou até a janela W expirar);
    3. Par `espera_parceiro` -> `pareamento`: calcula `t_pareamento - t_espera_parceiro` do líder
       (recortado ao intervalo `[t_aq, t_fim]`).
    """
    tot: dict[str, float] = {}
    for e in eventos:
        if e.t < t_aq:
            continue
        if e.tipo in ("amarracao_fila", "amarracao_desmembramento"):
            tot[e.local] = tot.get(e.local, 0.0) + float(e.detalhes.get("duracao_s", 0.0))
        elif e.tipo == "parceiro_nao_veio":
            tot[e.local] = tot.get(e.local, 0.0) + float(e.detalhes.get("espera_s", 0.0))
    # Adiciona o tempo de espera efetiva de quem esperou parceiro e acabou pareando.
    espera_inicio: dict[tuple[str, str], float] = {}
    for e in eventos:
        if e.tipo == "espera_parceiro":
            espera_inicio[(e.local, e.comboio_id)] = e.t
        elif e.tipo == "pareamento":
            lider = e.detalhes.get("lider")
            chave = (e.local, lider)
            if chave in espera_inicio:
                t_ini = espera_inicio.pop(chave)
                if e.t >= t_aq:
                    tot[e.local] = tot.get(e.local, 0.0) + max(0.0, min(e.t, t_fim) - max(t_ini, t_aq))
    return tot


def calcular_kpis(log: "LogEventos", horizonte_s: Optional[float] = None,
                  n_bercos: Optional[dict[str, int]] = None,
                  demanda: Optional[dict] = None, aquecimento_s: float = 0.0,
                  nomes_estruturas: Optional[dict[str, str]] = None,
                  tipos_estruturas: Optional[dict[str, str]] = None) -> dict:
    """Consolida os KPIs completos de uma rodada a partir de `LogEventos`.

    Devolve um dicionário com 7 seções:
    1. `geral`: horizonte, total de eventos, comboios, empresas, distância total e tonelagens;
    2. `auditoria_velocidade`: quantos arcos e % da distância usaram velocidade ASSUMIDA do cenário;
    3. `viagens`: ciclo, distância e tonelagem por `viagem_id` (ou por comboio em cenários sem `executar_viagem`);
    4. `estruturas`: filas, utilização, tempo em ponto de espera, desmembramentos, eclusagens/travessias e pares;
    5. `coordenacao`: total de pareamentos e passagens economizadas;
    6. `zonas_criticas`: passagens, tempo dentro da zona, reduções de velocidade e esperas;
    7. `terminais`: operações, tonelagem total e por produto, filas e utilização multi-berço.

    Parâmetros:
    - `horizonte_s`: duração total da simulação em segundos (denominador da utilização; se omitido,
      usa o timestamp do último evento registrado).
    - `n_bercos`: mapa opcional `{estrutura_id: qtd_bercos}` para calcular `utilizacao_bercos` de terminais
      com múltiplos berços (se omitido, usa o número de berços distintos observados no log).
    """
    # Aquecimento (warm-up): `t_aq` delimita o fim do transiente inicial e `t_fim` o instante absoluto final.
    todos_evs = log.eventos
    t_aq = max(0.0, float(aquecimento_s))
    evs = [e for e in todos_evs if e.t >= t_aq] if t_aq > 0 else todos_evs
    t_max = max((e.t for e in todos_evs), default=0.0)
    t_fim = t_max if horizonte_s is None else float(horizonte_s)
    janela_obs = max(0.0, t_fim - t_aq)   # duração observada: denominador das utilizações
    n_bercos = n_bercos or {}

    def _recorte(t0: float, t1: float) -> float:
        """Frações de um intervalo `[t0, t1]` que caem dentro da janela observada `[t_aq, t_fim]`."""
        return max(0.0, min(t1, t_fim) - max(t0, t_aq))

    # -------------------------------------------------------------------------------------- 1. Geral e auditoria
    arcos = [e for e in evs if e.tipo == "percurso_arco"]
    dist_total_m = sum(float(e.detalhes.get("extensao_m", 0.0)) for e in arcos)
    arcos_assumidos = [e for e in arcos if e.detalhes.get("velocidade_assumida")]
    dist_assumida_m = sum(float(e.detalhes.get("extensao_m", 0.0)) for e in arcos_assumidos)

    fins_term = [e for e in evs if e.tipo == "fim_operacao_terminal"]
    ton_carregada = sum(float(e.detalhes.get("tonelagem_movimentada_t", 0.0))
                        for e in fins_term if e.detalhes.get("operacao") == "carregamento")
    ton_descarregada = sum(float(e.detalhes.get("tonelagem_movimentada_t", 0.0))
                           for e in fins_term if e.detalhes.get("operacao") == "descarregamento")

    geral = {
        "tempo_total_s": janela_obs,
        "tempo_total_h": janela_obs / 3600.0,
        "total_eventos": len(evs),
        "comboios": sorted({e.comboio_id for e in evs}),
        "empresas": sorted({e.empresa for e in evs}),
        "distancia_total_km": dist_total_m / 1000.0,
        "tonelagem_carregada_t": ton_carregada,
        "tonelagem_descarregada_t": ton_descarregada,
    }

    auditoria_velocidade = {
        "arcos_percorridos": len(arcos),
        "arcos_velocidade_assumida": len(arcos_assumidos),
        "pct_distancia_assumida": (dist_assumida_m / dist_total_m) if dist_total_m > 0 else 0.0,
    }

    # -------------------------------------------------------------------------------------- 2. Viagens
    viagens: dict[str, dict] = {}
    inicios_v = [e for e in evs if e.tipo == "inicio_viagem"]
    if inicios_v:
        # Cenários rodados via `executar_viagem` / `rodar_entrada`: 1 entrada por `viagem_id`.
        fins_v = {e.detalhes.get("viagem_id"): e for e in evs if e.tipo == "fim_viagem"}
        for ini in inicios_v:
            vid = ini.detalhes.get("viagem_id") or ini.comboio_id
            fim = fins_v.get(vid)
            t0 = ini.t
            t1 = fim.t if fim is not None else max((e.t for e in evs if e.comboio_id == ini.comboio_id), default=t0)
            # [AUDITORIA] A distância por viagem filtra arcos do comboio dentro de `[t0, t1]` com tolerância 1e-9;
            # se duas viagens consecutivas do mesmo comboio começam exatamente no mesmo `t1 == t0_prox`, um arco
            # instantâneo na fronteira (raro) poderia ser contado em ambas.
            dist_v = sum(float(e.detalhes.get("extensao_m", 0.0)) for e in arcos
                         if e.comboio_id == ini.comboio_id and t0 - 1e-9 <= e.t <= t1 + 1e-9)
            t_car = sum(float(e.detalhes.get("tonelagem_movimentada_t", 0.0)) for e in fins_term
                        if e.detalhes.get("viagem_id") == vid and e.detalhes.get("operacao") == "carregamento")
            t_des = sum(float(e.detalhes.get("tonelagem_movimentada_t", 0.0)) for e in fins_term
                        if e.detalhes.get("viagem_id") == vid and e.detalhes.get("operacao") == "descarregamento")
            viagens[vid] = {
                "comboio_id": ini.comboio_id,
                "empresa": ini.empresa,
                "origem": ini.detalhes.get("origem"),
                "destino": ini.detalhes.get("destino"),
                "produto": ini.detalhes.get("produto"),
                "volta": bool(ini.detalhes.get("volta", False)),
                "inicio_s": t0,
                "fim_s": t1,
                "tempo_ciclo_s": t1 - t0,
                "tempo_ciclo_h": (t1 - t0) / 3600.0,
                "distancia_km": dist_v / 1000.0,
                "tonelagem_carregada_t": t_car,
                "tonelagem_descarregada_t": t_des,
            }
    else:
        # Cenários rodados diretamente via `executar_rota` / `rodar_cenario` (sem `executar_viagem`): 1 entrada por comboio.
        for cid in geral["comboios"]:
            ec = [e for e in evs if e.comboio_id == cid]
            t0, t1 = ec[0].t, ec[-1].t
            dist_c = sum(float(e.detalhes.get("extensao_m", 0.0)) for e in arcos if e.comboio_id == cid)
            t_car = sum(float(e.detalhes.get("tonelagem_movimentada_t", 0.0)) for e in fins_term
                        if e.comboio_id == cid and e.detalhes.get("operacao") == "carregamento")
            t_des = sum(float(e.detalhes.get("tonelagem_movimentada_t", 0.0)) for e in fins_term
                        if e.comboio_id == cid and e.detalhes.get("operacao") == "descarregamento")
            viagens[cid] = {
                "comboio_id": cid,
                "empresa": ec[0].empresa,
                "origem": None,
                "destino": None,
                "produto": None,
                "volta": False,
                "inicio_s": t0,
                "fim_s": t1,
                "tempo_ciclo_s": t1 - t0,
                "tempo_ciclo_h": (t1 - t0) / 3600.0,
                "distancia_km": dist_c / 1000.0,
                "tonelagem_carregada_t": t_car,
                "tonelagem_descarregada_t": t_des,
            }

    # -------------------------------------------------------------------------------------- 3. Estruturas (eclusa/ponte/canal)
    estruturas: dict[str, dict] = {}
    espera_pe = _tempo_espera_pe_por_estrutura(todos_evs, t_aq=t_aq, t_fim=t_fim)

    def _est(eid: str) -> dict:
        if eid not in estruturas:
            estruturas[eid] = {
                "nome": (nomes_estruturas or {}).get(eid, eid),
                "tipo": (tipos_estruturas or {}).get(eid, ""),
                "autorizacoes": 0,
                "espera_fila_total_s": 0.0,
                "espera_fila_media_s": 0.0,
                "espera_fila_max_s": 0.0,
                "tempo_ocupado_s": 0.0,
                "utilizacao": 0.0,
                "tempo_espera_pe_s": espera_pe.get(eid, 0.0),
                "desmembramentos": 0,
                "eclusagens": 0,
                "eclusagens_vazias": 0,
                "travessias": 0,
                "travessias_vazias": 0,
                "reposicionamentos": 0,
                "pareamentos": 0,
            }
        return estruturas[eid]

    # Pareia `autorizado` -> `liberou_eclusa`/`liberou_travessia` em `todos_evs` para recortar intervalos
    # que cruzam `t_aq` e ignorar na fila quem entrou antes de `t_aq`.
    aut_aberta: dict[str, float] = {}
    for e in todos_evs:
        if e.tipo == "autorizado":
            aut_aberta[e.local] = e.t
            esp = float(e.detalhes.get("espera_fila_s", 0.0))
            t_cheg = e.t - esp
            if e.t >= t_aq and (t_aq <= 0.0 or t_cheg >= t_aq - 1e-9):
                d = _est(e.local)
                d["autorizacoes"] += 1
                d["espera_fila_total_s"] += esp
                d["espera_fila_max_s"] = max(d["espera_fila_max_s"], esp)
        elif e.tipo in ("liberou_eclusa", "liberou_travessia"):
            if e.local in aut_aberta:
                t_ini = aut_aberta.pop(e.local)
                occ = _recorte(t_ini, e.t)
                if occ > 0 or e.t >= t_aq:
                    _est(e.local)["tempo_ocupado_s"] += occ
        elif e.t < t_aq:
            continue
        elif e.tipo in ("desmembra", "desmembra_coordenado"):
            _est(e.local)["desmembramentos"] += 1
        elif e.tipo == "inicio_eclusagem":
            d = _est(e.local)
            d["eclusagens"] += 1
            if e.detalhes.get("retorno_vazio"):
                d["eclusagens_vazias"] += 1
        elif e.tipo == "inicio_travessia":
            d = _est(e.local)
            d["travessias"] += 1
            if e.detalhes.get("retorno_vazio"):
                d["travessias_vazias"] += 1
        elif e.tipo == "inicio_reposicionamento":
            _est(e.local)["reposicionamentos"] += 1
        elif e.tipo == "pareamento":
            _est(e.local)["pareamentos"] += 1

    # Fecha ocupações em andamento no instante `t_fim` (A5 + C1).
    for eid, t_ini in aut_aberta.items():
        occ = _recorte(t_ini, t_fim)
        if occ > 0 or t_ini >= t_aq:
            _est(eid)["tempo_ocupado_s"] += occ

    for eid, d in estruturas.items():
        if d["autorizacoes"] > 0:
            d["espera_fila_media_s"] = d["espera_fila_total_s"] / d["autorizacoes"]
        if janela_obs > 0:
            d["utilizacao"] = d["tempo_ocupado_s"] / janela_obs

    # -------------------------------------------------------------------------------------- 4. Coordenação
    pares = [e for e in evs if e.tipo == "pareamento"]
    pass_com = sum(int(e.detalhes.get("passagens_com_coordenacao", 0)) for e in pares)
    pass_sem = sum(int(e.detalhes.get("passagens_sem", 0)) for e in pares)
    coordenacao = {
        "n_pareamentos": len(pares),
        "passagens_com_coordenacao": pass_com,
        "passagens_sem_coordenacao": pass_sem,
        "passagens_economizadas": pass_sem - pass_com,
        "esperas_parceiro": sum(1 for e in evs if e.tipo == "espera_parceiro"),
        "parceiros_nao_vieram": sum(1 for e in evs if e.tipo == "parceiro_nao_veio"),
        "total_eclusagens": sum(d["eclusagens"] for d in estruturas.values()),
        "total_eclusagens_vazias": sum(d["eclusagens_vazias"] for d in estruturas.values()),
        "total_travessias": sum(d["travessias"] for d in estruturas.values()),
        "total_travessias_vazias": sum(d["travessias_vazias"] for d in estruturas.values()),
    }

    # -------------------------------------------------------------------------------------- 5. Zonas críticas
    zonas_criticas: dict[str, dict] = {}

    def _zona(zid: str) -> dict:
        if zid not in zonas_criticas:
            zonas_criticas[zid] = {
                "passagens": 0,
                "tempo_dentro_total_s": 0.0,
                "esperas": 0,
                "espera_total_s": 0.0,
                "espera_max_s": 0.0,
                "reducoes_velocidade": 0,
                "atraso_previsto_total_s": 0.0,
            }
        return zonas_criticas[zid]

    # Pareia `entrada_zona` -> `saida_zona` por `(zona_id, comboio_id)` recortando ao intervalo `[t_aq, t_fim]`.
    dentro_zona: dict[tuple[str, str], float] = {}
    for e in todos_evs:
        if e.tipo == "entrada_zona":
            dentro_zona[(e.local, e.comboio_id)] = e.t
            if e.t >= t_aq:
                _zona(e.local)["passagens"] += 1
        elif e.tipo == "saida_zona":
            chave = (e.local, e.comboio_id)
            if chave in dentro_zona:
                occ = _recorte(dentro_zona.pop(chave), e.t)
                if occ > 0 or e.t >= t_aq:
                    _zona(e.local)["tempo_dentro_total_s"] += occ
        elif e.t < t_aq:
            continue
        elif e.tipo == "espera_zona":
            z = _zona(e.local)
            dur = float(e.detalhes.get("duracao_s", 0.0))
            z["esperas"] += 1
            z["espera_total_s"] += dur
            z["espera_max_s"] = max(z["espera_max_s"], dur)
        elif e.tipo == "reducao_velocidade_zona":
            z = _zona(e.local)
            z["reducoes_velocidade"] += 1
            z["atraso_previsto_total_s"] += float(e.detalhes.get("atraso_previsto_s", 0.0))

    # Fecha passagens em andamento dentro de zonas críticas no instante `t_fim` (A5 + C1).
    for (zid, _), t_ini in dentro_zona.items():
        occ = _recorte(t_ini, t_fim)
        if occ > 0 or t_ini >= t_aq:
            _zona(zid)["tempo_dentro_total_s"] += occ

    # -------------------------------------------------------------------------------------- 6. Terminais
    terminais: dict[str, dict] = {}
    bercos_vistos: dict[str, set[str]] = {}
    # Chave `(terminal_id, berco)` permite rastrear múltiplos berços operando em paralelo sem se confundirem.
    berco_aberto: dict[tuple[str, str], float] = {}
    op_aberta: dict[tuple[str, str], float] = {}

    def _term(eid: str) -> dict:
        if eid not in terminais:
            terminais[eid] = {
                "nome": (nomes_estruturas or {}).get(eid, eid),
                "operacoes": 0,
                "carregamentos": 0,
                "descarregamentos": 0,
                "tonelagem_movimentada_t": 0.0,
                "tonelagem_por_produto": {},
                "espera_fila_total_s": 0.0,
                "espera_fila_media_s": 0.0,
                "espera_fila_max_s": 0.0,
                "tempo_operacao_total_s": 0.0,
                "tempo_berco_ocupado_s": 0.0,
                "n_bercos": n_bercos.get(eid, 1),
                "utilizacao_bercos": 0.0,
            }
        return terminais[eid]

    autorizacoes_term: dict[str, int] = {}
    for e in todos_evs:
        if e.tipo == "autorizado_terminal":
            berco = e.detalhes.get("berco") or "berco_1"
            berco_aberto[(e.local, berco)] = e.t
            esp = float(e.detalhes.get("espera_fila_s", 0.0))
            t_cheg = e.t - esp
            if e.t >= t_aq:
                t = _term(e.local)
                bercos_vistos.setdefault(e.local, set()).add(berco)
                if t_aq <= 0.0 or t_cheg >= t_aq - 1e-9:
                    autorizacoes_term[e.local] = autorizacoes_term.get(e.local, 0) + 1
                    t["espera_fila_total_s"] += esp
                    t["espera_fila_max_s"] = max(t["espera_fila_max_s"], esp)
        elif e.tipo == "inicio_operacao_terminal":
            berco = e.detalhes.get("berco") or "berco_1"
            op_aberta[(e.local, berco)] = e.t
            if e.t >= t_aq:
                _term(e.local)
        elif e.tipo == "fim_operacao_terminal":
            berco = e.detalhes.get("berco") or "berco_1"
            chave = (e.local, berco)
            if chave in op_aberta:
                occ = _recorte(op_aberta.pop(chave), e.t)
                if occ > 0 or e.t >= t_aq:
                    _term(e.local)["tempo_operacao_total_s"] += occ
                    bercos_vistos.setdefault(e.local, set()).add(berco)
            if e.t >= t_aq:
                t = _term(e.local)
                op = e.detalhes.get("operacao")
                ton = float(e.detalhes.get("tonelagem_movimentada_t", 0.0))
                t["operacoes"] += 1
                if op == "carregamento":
                    t["carregamentos"] += 1
                elif op == "descarregamento":
                    t["descarregamentos"] += 1
                t["tonelagem_movimentada_t"] += ton
                # Correção N4: contabiliza `tonelagem_por_produto` tanto na carga quanto na descarga.
                prod = e.detalhes.get("produto_movimentado") or e.detalhes.get("produto")
                if prod:
                    t["tonelagem_por_produto"][prod] = t["tonelagem_por_produto"].get(prod, 0.0) + ton
        elif e.tipo == "liberou_terminal":
            berco = e.detalhes.get("berco") or "berco_1"
            chave = (e.local, berco)
            if chave in berco_aberto:
                occ = _recorte(berco_aberto.pop(chave), e.t)
                if occ > 0 or e.t >= t_aq:
                    _term(e.local)["tempo_berco_ocupado_s"] += occ
                    bercos_vistos.setdefault(e.local, set()).add(berco)

    # Fecha operações e ocupações de berço em andamento no instante `t_fim` (A5 + C1).
    for (eid, _), t_ini in op_aberta.items():
        occ = _recorte(t_ini, t_fim)
        if occ > 0 or t_ini >= t_aq:
            _term(eid)["tempo_operacao_total_s"] += occ
    for (eid, berco), t_ini in berco_aberto.items():
        occ = _recorte(t_ini, t_fim)
        if occ > 0 or t_ini >= t_aq:
            _term(eid)["tempo_berco_ocupado_s"] += occ
            bercos_vistos.setdefault(eid, set()).add(berco)

    # Utilização multi-berço: divide a soma do tempo ocupado de todos os berços pela capacidade total `nb * janela_obs`.
    for eid, t in terminais.items():
        nb = n_bercos.get(eid) or max(1, len(bercos_vistos.get(eid, set())))
        t["n_bercos"] = nb
        n_aut = autorizacoes_term.get(eid, 0)
        if n_aut > 0:
            t["espera_fila_media_s"] = t["espera_fila_total_s"] / n_aut
        if janela_obs > 0:
            t["utilizacao_bercos"] = t["tempo_berco_ocupado_s"] / (nb * janela_obs)

    # -------------------------------------------------------------------------------------- 7. Comboios e empresas
    comboios: dict[str, dict] = {}
    for cid in sorted({v["comboio_id"] for v in viagens.values()}):
        vs = [v for v in viagens.values() if v["comboio_id"] == cid]
        ciclos = [v["tempo_ciclo_h"] for v in vs]
        comboios[cid] = {
            "empresa": vs[0]["empresa"],
            "n_viagens": len(vs),
            "tempo_ciclo_medio_h": sum(ciclos) / len(ciclos),
            "tempo_ciclo_min_h": min(ciclos),
            "tempo_ciclo_max_h": max(ciclos),
            "distancia_total_km": sum(v["distancia_km"] for v in vs),
            "tonelagem_carregada_t": sum(v["tonelagem_carregada_t"] for v in vs),
            "tonelagem_descarregada_t": sum(v["tonelagem_descarregada_t"] for v in vs),
        }

    empresas: dict[str, dict] = {}
    emps_dem = {k for k in demanda.get("por_empresa", {}) if k != "Compartilhada"} if demanda else set()
    emps_todas = sorted({c["empresa"] for c in comboios.values()} | emps_dem)
    for emp in emps_todas:
        vs = [v for v in viagens.values() if v["empresa"] == emp]
        ciclos = [v["tempo_ciclo_h"] for v in vs]
        reg = {
            "n_comboios_ativos": len({v["comboio_id"] for v in vs}),
            "n_viagens": len(vs),
            "tempo_ciclo_medio_h": (sum(ciclos) / len(ciclos)) if ciclos else 0.0,
            "distancia_total_km": sum(v["distancia_km"] for v in vs),
            "tonelagem_carregada_t": sum(v["tonelagem_carregada_t"] for v in vs),
            "tonelagem_descarregada_t": sum(v["tonelagem_descarregada_t"] for v in vs),
        }
        if demanda and emp in demanda.get("por_empresa", {}):
            de = demanda["por_empresa"][emp]
            reg.update({
                "planejado_t": float(de["planejado_t"]),
                "entregue_t": float(de["entregue_t"]),
                "saldo_t": float(de["saldo_t"]),
                "viagens_cheias": int(de["viagens_cheias"]),
                "viagens_parciais": int(de["viagens_parciais"]),
            })
        elif demanda is not None:
            reg["entregue_t"] = float(reg["tonelagem_descarregada_t"])
        empresas[emp] = reg

    saida = {
        "geral": geral,
        "viagens": viagens,
        "estruturas": estruturas,
        "coordenacao": coordenacao,
        "zonas_criticas": zonas_criticas,
        "terminais": terminais,
        "comboios": comboios,
        "empresas": empresas,
        "auditoria_velocidade": auditoria_velocidade,
    }
    if demanda is not None:
        saida["demanda"] = demanda
    return saida


def comparar_ab(ctx_sem: "Contexto", ctx_com: "Contexto") -> dict:
    """Compara os KPIs do mesmo cenário rodado SEM e COM coordenação (idealmente com a mesma semente).

    Devolve os dois dicionários de KPIs + a seção `delta` com as economias absolutas e percentuais
    (valores positivos em `delta` significam GANHO com a coordenação).
    """
    k_sem = ctx_sem.kpis()
    k_com = ctx_com.kpis()
    t0, t1 = k_sem["geral"]["tempo_total_s"], k_com["geral"]["tempo_total_s"]
    e0, e1 = k_sem["coordenacao"]["total_eclusagens"], k_com["coordenacao"]["total_eclusagens"]
    tr0, tr1 = k_sem["coordenacao"]["total_travessias"], k_com["coordenacao"]["total_travessias"]
    f0 = sum(d["espera_fila_total_s"] for d in k_sem["estruturas"].values())
    f1 = sum(d["espera_fila_total_s"] for d in k_com["estruturas"].values())
    return {
        "semente_sem": ctx_sem.params.semente,
        "semente_com": ctx_com.params.semente,
        "sem_coordenacao": k_sem,
        "com_coordenacao": k_com,
        "delta": {
            "tempo_economizado_s": t0 - t1,
            "tempo_economizado_min": (t0 - t1) / 60.0,
            "tempo_economizado_pct": ((t0 - t1) / t0) if t0 > 0 else 0.0,
            "eclusagens_economizadas": e0 - e1,
            "travessias_economizadas": tr0 - tr1,
            "passagens_economizadas_pares": k_com["coordenacao"]["passagens_economizadas"],
            "fila_estruturas_economizada_s": f0 - f1,
            "n_pareamentos": k_com["coordenacao"]["n_pareamentos"],
        },
    }


def kpis_para_dataframes(kpis: dict, incluir_frota: bool = False) -> dict:
    """Converte cada seção de `calcular_kpis()` em um `pandas.DataFrame` tabular pronto para análise/exportação."""
    import pandas as pd

    dfs = {}
    geral = dict(kpis["geral"])
    geral["comboios"] = ";".join(geral["comboios"])
    geral["empresas"] = ";".join(geral["empresas"])
    # Achata `geral`, `coordenacao` e `auditoria_velocidade` em uma única linha-resumo na tabela `geral`.
    dfs["geral"] = pd.DataFrame([{**geral, **kpis["coordenacao"], **kpis["auditoria_velocidade"]}])
    dfs["viagens"] = pd.DataFrame([{"viagem_id": vid, **d} for vid, d in kpis["viagens"].items()])
    dfs["estruturas"] = pd.DataFrame([{"estrutura_id": eid, **d} for eid, d in kpis["estruturas"].items()])
    dfs["zonas_criticas"] = pd.DataFrame([{"zona_id": zid, **d} for zid, d in kpis["zonas_criticas"].items()])
    linhas_term = []
    for eid, d in kpis["terminais"].items():
        row = {"estrutura_id": eid, **d}
        row["tonelagem_por_produto"] = "; ".join(f"{k}:{v:g}" for k, v in sorted(d["tonelagem_por_produto"].items()))
        linhas_term.append(row)
    dfs["terminais"] = pd.DataFrame(linhas_term)
    if incluir_frota:
        dfs["empresas"] = pd.DataFrame([{"empresa": emp, **d} for emp, d in kpis.get("empresas", {}).items()])
        dfs["comboios"] = pd.DataFrame([{"comboio_id": cid, **d} for cid, d in kpis.get("comboios", {}).items()])
    if kpis.get("demanda"):
        dem = kpis["demanda"]
        dfs["demanda_mes"] = pd.DataFrame([{"mes": m, **d} for m, d in sorted(dem.get("por_mes", {}).items())])
        dfs["demanda_empresa"] = pd.DataFrame([{"empresa": emp, **d} for emp, d in sorted(dem.get("por_empresa", {}).items())])
        if incluir_frota:
            dfs["demanda_produto"] = pd.DataFrame([{"produto": p, **d} for p, d in sorted(dem.get("por_produto", {}).items())])
    return dfs


def exportar_kpis_xlsx(kpis: dict, caminho: str) -> None:
    """Exporta todas as tabelas de KPIs para um único arquivo Excel `.xlsx` (uma aba por seção)."""
    import pandas as pd

    dfs = kpis_para_dataframes(kpis)
    Path(caminho).parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(caminho, engine="openpyxl") as writer:
        for nome, df in dfs.items():
            df.to_excel(writer, sheet_name=nome[:31], index=False)


def exportar_kpis_csv(kpis: dict, pasta: str, prefixo: str = "kpi_") -> list[str]:
    """Exporta cada seção de KPIs como um arquivo CSV separado (UTF-8 com BOM para abrir direto no Excel)."""
    dfs = kpis_para_dataframes(kpis)
    destino = Path(pasta)
    destino.mkdir(parents=True, exist_ok=True)
    arquivos = []
    for nome, df in dfs.items():
        arq = destino / f"{prefixo}{nome}.csv"
        df.to_csv(arq, index=False, encoding="utf-8-sig")
        arquivos.append(str(arq))
    return arquivos
