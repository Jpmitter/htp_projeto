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

from .demanda import dias_do_mes, segundos_inicio_mes

if TYPE_CHECKING:
    from .log import LogEventos
    from .simulacao import Contexto

_MESES_CURTOS = {
    1: "Jan", 2: "Fev", 3: "Mar", 4: "Abr", 5: "Mai", 6: "Jun",
    7: "Jul", 8: "Ago", 9: "Set", 10: "Out", 11: "Nov", 12: "Dez",
}


def _decompor_segmentos_viagem(segs: list, dist_efetiva_km: float, dist_rota_km: float,
                               tempo_ciclo_s: float) -> dict:
    """Consolida tempos por categoria (C13) e velocidades comerciais / obras de arte (C14) de uma viagem."""
    nav_livre_s = sum(float(s.detalhes.get("navegacao_livre_s", 0.0)) for s in segs)
    esp_zona_s = sum(float(s.detalhes.get("espera_zona_s", 0.0)) for s in segs)
    fila_orig_s = sum(float(s.detalhes.get("fila_s", 0.0)) for s in segs
                      if s.detalhes.get("tipo_segmento") == "terminal"
                      and s.detalhes.get("operacao_terminal") == "carregamento")
    fila_dest_s = sum(float(s.detalhes.get("fila_s", 0.0)) for s in segs
                      if s.detalhes.get("tipo_segmento") == "terminal"
                      and s.detalhes.get("operacao_terminal") == "descarregamento")
    op_term_s = sum(float(s.detalhes.get("operacao_terminal_s", 0.0)) for s in segs
                    if s.detalhes.get("tipo_segmento") == "terminal")
    fila_ecl_s = sum(float(s.detalhes.get("fila_s", 0.0)) for s in segs
                     if s.detalhes.get("tipo_segmento") == "eclusa")
    transp_ecl_s = sum(float(s.detalhes.get("transposicao_s", 0.0)) for s in segs
                       if s.detalhes.get("tipo_segmento") == "eclusa")
    cam_ecl_s = sum(float(s.detalhes.get("camara_s", 0.0)) for s in segs
                    if s.detalhes.get("tipo_segmento") == "eclusa")
    aprox_desm_ecl_s = max(0.0, transp_ecl_s - cam_ecl_s)
    fila_pc_s = sum(float(s.detalhes.get("fila_s", 0.0)) for s in segs
                    if s.detalhes.get("tipo_segmento") in ("ponte", "canal"))
    ponte_s = sum(float(s.detalhes.get("transposicao_s", 0.0)) for s in segs
                  if s.detalhes.get("tipo_segmento") == "ponte")
    canal_s = sum(float(s.detalhes.get("transposicao_s", 0.0)) for s in segs
                  if s.detalhes.get("tipo_segmento") == "canal")
    transp_pc_s = ponte_s + canal_s
    esp_parc_s = sum(float(s.detalhes.get("espera_parceiro_s", 0.0)) for s in segs)
    n_desm = sum(1 for s in segs if s.detalhes.get("desmembrou"))

    t_transito_h = (nav_livre_s + transp_ecl_s + transp_pc_s) / 3600.0
    t_ciclo_livre_h = t_transito_h + (op_term_s / 3600.0)
    t_ciclo_h = tempo_ciclo_s / 3600.0
    d_ref = dist_rota_km if dist_rota_km > 0 else dist_efetiva_km

    return {
        "distancia_efetiva_km": dist_efetiva_km,
        "distancia_rota_km": d_ref,
        "n_desmembramentos": n_desm,
        "navegacao_livre_s": nav_livre_s,
        "navegacao_livre_h": nav_livre_s / 3600.0,
        "fila_terminal_origem_s": fila_orig_s,
        "fila_terminal_origem_h": fila_orig_s / 3600.0,
        "fila_terminal_destino_s": fila_dest_s,
        "fila_terminal_destino_h": fila_dest_s / 3600.0,
        "fila_eclusas_s": fila_ecl_s,
        "fila_eclusas_h": fila_ecl_s / 3600.0,
        "fila_pontes_canais_s": fila_pc_s,
        "fila_pontes_canais_h": fila_pc_s / 3600.0,
        "operacao_terminal_s": op_term_s,
        "operacao_terminal_h": op_term_s / 3600.0,
        "transposicao_eclusa_s": transp_ecl_s,
        "transposicao_eclusa_h": transp_ecl_s / 3600.0,
        "transposicao_ponte_canal_s": transp_pc_s,
        "transposicao_ponte_canal_h": transp_pc_s / 3600.0,
        "espera_parceiro_s": esp_parc_s,
        "espera_parceiro_h": esp_parc_s / 3600.0,
        "espera_zona_s": esp_zona_s,
        "espera_zona_h": esp_zona_s / 3600.0,
        "camara_eclusa_s": cam_ecl_s,
        "aproximacao_desmembramento_eclusa_s": aprox_desm_ecl_s,
        "ponte_s": ponte_s,
        "canal_s": canal_s,
        "vel_comercial_transito_kmh": (d_ref / t_transito_h) if t_transito_h > 0 else 0.0,
        "vel_comercial_ciclo_livre_kmh": (d_ref / t_ciclo_livre_h) if t_ciclo_livre_h > 0 else 0.0,
        "vel_comercial_efetiva_kmh": (d_ref / t_ciclo_h) if t_ciclo_h > 0 else 0.0,
    }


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
                  tipos_estruturas: Optional[dict[str, str]] = None,
                  bissexto: bool = False,
                  bercos_terminais: Optional[dict[str, list[str]]] = None,
                  until_s: Optional[float] = None,
                  mes_inicial: Optional[int] = None,
                  mes_final: Optional[int] = None) -> dict:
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
    fim_segs = [e for e in evs if e.tipo == "fim_segmento"]
    segs_por_vid: dict[str, list] = {}
    for s in fim_segs:
        vid_s = s.detalhes.get("viagem_id")
        if vid_s:
            segs_por_vid.setdefault(vid_s, []).append(s)

    inicios_v = [e for e in evs if e.tipo == "inicio_viagem"]
    if inicios_v:
        # Cenários rodados via `executar_viagem` / `rodar_entrada`: 1 entrada por `viagem_id`.
        fins_v = {e.detalhes.get("viagem_id"): e for e in evs if e.tipo == "fim_viagem"}
        voltas_v = {e.detalhes.get("viagem_id"): e for e in evs if e.tipo == "inicio_volta"}
        for ini in inicios_v:
            vid = ini.detalhes.get("viagem_id") or ini.comboio_id
            fim = fins_v.get(vid)
            vol_ev = voltas_v.get(vid)
            t0 = ini.t
            t1 = fim.t if fim is not None else max((e.t for e in evs if e.comboio_id == ini.comboio_id), default=t0)
            dist_v = sum(float(e.detalhes.get("extensao_m", 0.0)) for e in arcos
                         if e.comboio_id == ini.comboio_id and t0 - 1e-9 <= e.t <= t1 + 1e-9)
            ext_ida_m = float(ini.detalhes.get("extensao_rota_m") or 0.0)
            ext_vol_m = float(vol_ev.detalhes.get("extensao_rota_m") or 0.0) if vol_ev is not None else 0.0
            dist_rota_km = (ext_ida_m + ext_vol_m) / 1000.0 if ext_ida_m > 0 else (dist_v / 1000.0)
            t_car = sum(float(e.detalhes.get("tonelagem_movimentada_t", 0.0)) for e in fins_term
                        if e.detalhes.get("viagem_id") == vid and e.detalhes.get("operacao") == "carregamento")
            t_des = sum(float(e.detalhes.get("tonelagem_movimentada_t", 0.0)) for e in fins_term
                        if e.detalhes.get("viagem_id") == vid and e.detalhes.get("operacao") == "descarregamento")
            segs_v = segs_por_vid.get(vid) or [s for s in fim_segs
                                               if s.comboio_id == ini.comboio_id and t0 - 1e-9 <= s.t <= t1 + 1e-9]
            decomp = _decompor_segmentos_viagem(segs_v, dist_v / 1000.0, dist_rota_km, t1 - t0)
            viagens[vid] = {
                "comboio_id": ini.comboio_id,
                "empresa": ini.empresa,
                "origem": ini.detalhes.get("origem"),
                "destino": ini.detalhes.get("destino"),
                "produto": ini.detalhes.get("produto"),
                "volta": bool(ini.detalhes.get("volta", False)),
                "concluida": fim is not None,
                "inicio_s": t0,
                "fim_s": t1,
                "tempo_ciclo_s": t1 - t0,
                "tempo_ciclo_h": (t1 - t0) / 3600.0,
                "distancia_km": dist_v / 1000.0,
                "tonelagem_carregada_t": t_car,
                "tonelagem_descarregada_t": t_des,
                **decomp,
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
            segs_c = [s for s in fim_segs if s.comboio_id == cid]
            decomp = _decompor_segmentos_viagem(segs_c, dist_c / 1000.0, dist_c / 1000.0, t1 - t0)
            viagens[cid] = {
                "comboio_id": cid,
                "empresa": ec[0].empresa,
                "origem": None,
                "destino": None,
                "produto": None,
                "volta": False,
                "concluida": True,
                "inicio_s": t0,
                "fim_s": t1,
                "tempo_ciclo_s": t1 - t0,
                "tempo_ciclo_h": (t1 - t0) / 3600.0,
                "distancia_km": dist_c / 1000.0,
                "tonelagem_carregada_t": t_car,
                "tonelagem_descarregada_t": t_des,
                **decomp,
            }

    # -------------------------------------------------------------------------------------- 3. Estruturas (eclusa/ponte/canal)
    estruturas: dict[str, dict] = {}
    espera_pe = _tempo_espera_pe_por_estrutura(todos_evs, t_aq=t_aq, t_fim=t_fim)
    intervalos_est: list[tuple[str, float, float, float]] = []   # (eid, t_ini, t_fim_occ, ratio_camara)

    def _est(eid: str) -> dict:
        if eid not in estruturas:
            estruturas[eid] = {
                "nome": (nomes_estruturas or {}).get(eid, eid),
                "tipo": (tipos_estruturas or {}).get(eid, ""),
                "autorizacoes": 0,
                "passagens": 0,
                "espera_fila_total_s": 0.0,
                "espera_fila_media_s": 0.0,
                "espera_fila_max_s": 0.0,
                "fila_total_h": 0.0,
                "fila_media_min": 0.0,
                "fila_max_h": 0.0,
                "tempo_ocupado_s": 0.0,
                "horas_ocupadas_h": 0.0,
                "utilizacao": 0.0,
                "tempo_camara_s": 0.0,
                "horas_camara_h": 0.0,
                "tempo_deslocamento_pe_s": 0.0,
                "horas_deslocamento_pe_h": 0.0,
                "pct_ocupacao_camara": 0.0,
                "pct_ocupacao_deslocamento_pe": 0.0,
                "utilizacao_so_camara": 0.0,
                "tempo_espera_pe_s": espera_pe.get(eid, 0.0),
                "espera_parceiro_sucesso_s": 0.0,
                "espera_parceiro_expirada_s": 0.0,
                "espera_parceiro_total_s": 0.0,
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
                dur_full = max(0.0, e.t - t_ini)
                cam_full = float(e.detalhes.get("tempo_camara_s", 0.0)) if e.tipo == "liberou_eclusa" else 0.0
                ratio_cam = min(1.0, max(0.0, cam_full / dur_full)) if dur_full > 0 else 0.0
                intervalos_est.append((e.local, t_ini, e.t, ratio_cam))
                occ = _recorte(t_ini, e.t)
                if occ > 0 or e.t >= t_aq:
                    d = _est(e.local)
                    d["tempo_ocupado_s"] += occ
                    if e.tipo == "liberou_eclusa":
                        d["tempo_camara_s"] += occ * ratio_cam
                        d["tempo_deslocamento_pe_s"] += occ * (1.0 - ratio_cam)
                    else:
                        d["tempo_deslocamento_pe_s"] += occ
        elif e.t < t_aq:
            continue
        elif e.tipo == "fim_espera_parceiro":
            d = _est(e.local)
            esp_ef = float(e.detalhes.get("espera_efetiva_s", 0.0))
            if e.detalhes.get("desfecho") == "pareado":
                d["espera_parceiro_sucesso_s"] += esp_ef
            else:
                d["espera_parceiro_expirada_s"] += esp_ef
            d["espera_parceiro_total_s"] = d["espera_parceiro_sucesso_s"] + d["espera_parceiro_expirada_s"]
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
        dur_open = max(0.0, t_fim - t_ini)
        cam_open = sum(float(ev.detalhes.get("duracao_s", 0.0)) for ev in todos_evs
                       if t_ini <= ev.t <= t_fim and (
                           (ev.tipo == "fim_eclusagem" and ev.local == eid)
                           or (ev.tipo == "percurso_arco" and ev.detalhes.get("estrutura_id") == eid
                               and ev.detalhes.get("fase") == "camara")
                       ))
        ratio_cam = min(1.0, max(0.0, cam_open / dur_open)) if dur_open > 0 else 0.0
        intervalos_est.append((eid, t_ini, t_fim, ratio_cam))
        occ = _recorte(t_ini, t_fim)
        if occ > 0 or t_ini >= t_aq:
            d = _est(eid)
            d["tempo_ocupado_s"] += occ
            d["tempo_camara_s"] += occ * ratio_cam
            d["tempo_deslocamento_pe_s"] += occ * (1.0 - ratio_cam)

    for eid, d in estruturas.items():
        if not d["tipo"]:
            d["tipo"] = "eclusa" if (d["eclusagens"] > 0 or d["tempo_camara_s"] > 0) else "travessia"
        d["passagens"] = d["eclusagens"] + d["travessias"]
        if d["autorizacoes"] > 0:
            d["espera_fila_media_s"] = d["espera_fila_total_s"] / d["autorizacoes"]
        d["fila_total_h"] = d["espera_fila_total_s"] / 3600.0
        d["fila_media_min"] = d["espera_fila_media_s"] / 60.0
        d["fila_max_h"] = d["espera_fila_max_s"] / 3600.0
        d["horas_ocupadas_h"] = d["tempo_ocupado_s"] / 3600.0
        d["horas_camara_h"] = d["tempo_camara_s"] / 3600.0
        d["horas_deslocamento_pe_h"] = d["tempo_deslocamento_pe_s"] / 3600.0
        if janela_obs > 0:
            d["utilizacao"] = d["tempo_ocupado_s"] / janela_obs
            d["utilizacao_so_camara"] = d["tempo_camara_s"] / janela_obs
        if d["tempo_ocupado_s"] > 0:
            d["pct_ocupacao_camara"] = d["tempo_camara_s"] / d["tempo_ocupado_s"]
            d["pct_ocupacao_deslocamento_pe"] = d["tempo_deslocamento_pe_s"] / d["tempo_ocupado_s"]

    # -------------------------------------------------------------------------------------- 4. Coordenação
    pares = [e for e in evs if e.tipo == "pareamento"]
    pass_com = sum(int(e.detalhes.get("passagens_com_coordenacao", 0)) for e in pares)
    pass_sem = sum(int(e.detalhes.get("passagens_sem", 0)) for e in pares)
    ecl_econ_pares = sum(int(e.detalhes.get("passagens_sem", 0)) - int(e.detalhes.get("passagens_com_coordenacao", 0))
                         for e in pares if estruturas.get(e.local, {}).get("tipo") == "eclusa")
    trav_econ_pares = (pass_sem - pass_com) - ecl_econ_pares
    esp_parc_suc_s = sum(d["espera_parceiro_sucesso_s"] for d in estruturas.values())
    esp_parc_exp_s = sum(d["espera_parceiro_expirada_s"] for d in estruturas.values())
    coordenacao = {
        "n_pareamentos": len(pares),
        "passagens_com_coordenacao": pass_com,
        "passagens_sem_coordenacao": pass_sem,
        "passagens_economizadas": pass_sem - pass_com,
        "eclusagens_economizadas_pares": ecl_econ_pares,
        "travessias_economizadas_pares": trav_econ_pares,
        "esperas_parceiro": sum(1 for e in evs if e.tipo == "espera_parceiro"),
        "parceiros_nao_vieram": sum(1 for e in evs if e.tipo == "parceiro_nao_veio"),
        "espera_parceiro_sucesso_s": esp_parc_suc_s,
        "espera_parceiro_expirada_s": esp_parc_exp_s,
        "espera_parceiro_total_s": esp_parc_suc_s + esp_parc_exp_s,
        "espera_parceiro_total_h": (esp_parc_suc_s + esp_parc_exp_s) / 3600.0,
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
    intervalos_berco: list[tuple[str, str, float, float]] = []   # (eid, berco, t_ini, t_fim_occ)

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
                t_ini_b = berco_aberto.pop(chave)
                intervalos_berco.append((e.local, berco, t_ini_b, e.t))
                occ = _recorte(t_ini_b, e.t)
                if occ > 0 or e.t >= t_aq:
                    _term(e.local)["tempo_berco_ocupado_s"] += occ
                    bercos_vistos.setdefault(e.local, set()).add(berco)

    # Fecha operações e ocupações de berço em andamento no instante `t_fim` (A5 + C1).
    for (eid, _), t_ini in op_aberta.items():
        occ = _recorte(t_ini, t_fim)
        if occ > 0 or t_ini >= t_aq:
            _term(eid)["tempo_operacao_total_s"] += occ
    for (eid, berco), t_ini in berco_aberto.items():
        intervalos_berco.append((eid, berco, t_ini, t_fim))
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

    # -------------------------------------------------------------------------------------- 8. Velocidade comercial global, obras de arte (C14) e utilização mensal (C13)
    viags_conc = [v for v in viagens.values() if v.get("concluida", True) and v["tempo_ciclo_s"] > 0]
    if viags_conc:
        geral["vel_comercial_transito_media_kmh"] = sum(v["vel_comercial_transito_kmh"] for v in viags_conc) / len(viags_conc)
        geral["vel_comercial_ciclo_livre_media_kmh"] = sum(v["vel_comercial_ciclo_livre_kmh"] for v in viags_conc) / len(viags_conc)
        geral["vel_comercial_efetiva_media_kmh"] = sum(v["vel_comercial_efetiva_kmh"] for v in viags_conc) / len(viags_conc)
        d_sum = sum(v["distancia_rota_km"] for v in viags_conc)
        t_tr_sum = sum(v["navegacao_livre_h"] + v["transposicao_eclusa_h"] + v["transposicao_ponte_canal_h"] for v in viags_conc)
        t_cl_sum = t_tr_sum + sum(v["operacao_terminal_h"] for v in viags_conc)
        geral["vel_comercial_transito_global_kmh"] = (d_sum / t_tr_sum) if t_tr_sum > 0 else 0.0
        geral["vel_comercial_ciclo_livre_global_kmh"] = (d_sum / t_cl_sum) if t_cl_sum > 0 else 0.0
    else:
        geral["vel_comercial_transito_media_kmh"] = 0.0
        geral["vel_comercial_ciclo_livre_media_kmh"] = 0.0
        geral["vel_comercial_efetiva_media_kmh"] = 0.0
        geral["vel_comercial_transito_global_kmh"] = 0.0
        geral["vel_comercial_ciclo_livre_global_kmh"] = 0.0

    n_ref_v = max(1, len(viags_conc))
    oa_cam_s = sum(v["camara_eclusa_s"] for v in viags_conc)
    oa_apr_s = sum(v["aproximacao_desmembramento_eclusa_s"] for v in viags_conc)
    oa_pon_s = sum(v["ponte_s"] for v in viags_conc)
    oa_can_s = sum(v["canal_s"] for v in viags_conc)
    oa_tot_s = oa_cam_s + oa_apr_s + oa_pon_s + oa_can_s
    ciclo_livre_tot_s = sum(
        v["navegacao_livre_s"] + v["transposicao_eclusa_s"] + v["transposicao_ponte_canal_s"] + v["operacao_terminal_s"]
        for v in viags_conc
    )
    obras_arte: dict[str, dict] = {}
    for cat, val_s in (
        ("camara_eclusa", oa_cam_s),
        ("aproximacao_desmembramento_eclusa", oa_apr_s),
        ("ponte", oa_pon_s),
        ("canal", oa_can_s),
        ("total_obras_arte", oa_tot_s),
    ):
        obras_arte[cat] = {
            "tempo_total_s": val_s,
            "tempo_total_h": val_s / 3600.0,
            "tempo_medio_por_viagem_h": (val_s / 3600.0) / n_ref_v if viags_conc else 0.0,
            "pct_obras_arte": (val_s / oa_tot_s) if oa_tot_s > 0 else 0.0,
            "pct_ciclo_estrutural_livre": (val_s / ciclo_livre_tot_s) if ciclo_livre_tot_s > 0 else 0.0,
        }

    # Utilização mensal por mês civil (ex.: fev–dez) para eclusas e cada berço de terminal (C13).
    m0 = mes_inicial if mes_inicial is not None else (int(demanda["mes_inicial"]) if demanda else None)
    m1 = mes_final if mes_final is not None else (int(demanda["mes_final"]) if demanda else m0)
    mensal_eclusas: list[dict] = []
    mensal_terminais: list[dict] = []
    if m0 is not None and m1 is not None and m1 >= m0:
        eclusas_ids = sorted(eid for eid, d in estruturas.items() if d["tipo"] == "eclusa")
        mapa_bercos: dict[str, list[str]] = {}
        for eid in sorted(terminais):
            if bercos_terminais and eid in bercos_terminais:
                mapa_bercos[eid] = sorted(bercos_terminais[eid])
            else:
                mapa_bercos[eid] = sorted(bercos_vistos.get(eid) or {"berco_1"})

        for m in range(m0, m1 + 1):
            a_m = segundos_inicio_mes(m, m0, bissexto)
            b_m = a_m + dias_do_mes(m, bissexto) * 86400.0
            w0 = max(a_m, t_aq)
            w1 = min(b_m, float(until_s)) if until_s is not None else b_m
            jan_m = max(0.0, w1 - w0)
            h_mes = jan_m / 3600.0
            m_nome = _MESES_CURTOS.get(m, f"M{m:02d}")

            for eid in eclusas_ids:
                occ_m = 0.0
                cam_m = 0.0
                for est_id, ti, tf, r_cam in intervalos_est:
                    if est_id == eid:
                        ov = max(0.0, min(tf, w1) - max(ti, w0))
                        occ_m += ov
                        cam_m += ov * r_cam
                ecls_m = sum(1 for ev in evs if ev.tipo == "inicio_eclusagem" and ev.local == eid and w0 <= ev.t < w1)
                desm_m = sum(1 for ev in evs if ev.tipo in ("desmembra", "desmembra_coordenado")
                             and ev.local == eid and w0 <= ev.t < w1)
                fila_m = sum(float(ev.detalhes.get("espera_fila_s", 0.0)) for ev in evs
                             if ev.tipo == "autorizado" and ev.local == eid and w0 <= ev.t < w1)
                mensal_eclusas.append({
                    "estrutura_id": eid,
                    "nome": estruturas[eid]["nome"],
                    "mes": m,
                    "mes_nome": m_nome,
                    "horas_disponiveis_h": h_mes,
                    "horas_ocupadas_h": occ_m / 3600.0,
                    "utilizacao": (occ_m / jan_m) if jan_m > 0 else 0.0,
                    "horas_camara_h": cam_m / 3600.0,
                    "utilizacao_so_camara": (cam_m / jan_m) if jan_m > 0 else 0.0,
                    "passagens": ecls_m,
                    "desmembramentos": desm_m,
                    "fila_total_h": fila_m / 3600.0,
                })

            for eid, lista_b in mapa_bercos.items():
                fila_t_m = sum(float(ev.detalhes.get("espera_fila_s", 0.0)) for ev in evs
                               if ev.tipo == "autorizado_terminal" and ev.local == eid and w0 <= ev.t < w1)
                for b_id in lista_b:
                    occ_b = sum(max(0.0, min(tf, w1) - max(ti, w0))
                                for tid, b_ev, ti, tf in intervalos_berco if tid == eid and b_ev == b_id)
                    ops_b = [ev for ev in evs if ev.tipo == "fim_operacao_terminal" and ev.local == eid
                             and (ev.detalhes.get("berco") or "berco_1") == b_id and w0 <= ev.t < w1]
                    ton_b = sum(float(ev.detalhes.get("tonelagem_movimentada_t", 0.0)) for ev in ops_b)
                    mensal_terminais.append({
                        "estrutura_id": eid,
                        "nome": terminais[eid]["nome"],
                        "berco": b_id,
                        "mes": m,
                        "mes_nome": m_nome,
                        "horas_disponiveis_h": h_mes,
                        "horas_ocupadas_h": occ_b / 3600.0,
                        "utilizacao_berco": (occ_b / jan_m) if jan_m > 0 else 0.0,
                        "operacoes": len(ops_b),
                        "tonelagem_movimentada_t": ton_b,
                        "fila_terminal_total_h": fila_t_m / 3600.0,
                    })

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
        "obras_arte": obras_arte,
        "utilizacao_mensal": {
            "eclusas": mensal_eclusas,
            "terminais": mensal_terminais,
        },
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


def kpis_para_dataframes(kpis: dict, incluir_frota: bool = False, incluir_padronizados: bool = False) -> dict:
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
    if incluir_padronizados or kpis.get("demanda"):
        if kpis.get("obras_arte"):
            dfs["obras_arte"] = pd.DataFrame([{"categoria": c, **d} for c, d in kpis["obras_arte"].items()])
        um = kpis.get("utilizacao_mensal") or {}
        if um.get("eclusas") is not None and (incluir_padronizados or um.get("eclusas")):
            dfs["utilizacao_mensal_eclusas"] = pd.DataFrame(um.get("eclusas", []))
        if um.get("terminais") is not None and (incluir_padronizados or um.get("terminais")):
            dfs["utilizacao_mensal_terminais"] = pd.DataFrame(um.get("terminais", []))
    return dfs


def exportar_kpis_xlsx(kpis: dict, caminho: str, incluir_frota: bool = False, incluir_padronizados: bool = False) -> None:
    """Exporta todas as tabelas de KPIs para um único arquivo Excel `.xlsx` (uma aba por seção)."""
    import pandas as pd

    dfs = kpis_para_dataframes(kpis, incluir_frota=incluir_frota, incluir_padronizados=incluir_padronizados)
    Path(caminho).parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(caminho, engine="openpyxl") as writer:
        for nome, df in dfs.items():
            df.to_excel(writer, sheet_name=nome[:31], index=False)


def exportar_kpis_csv(kpis: dict, pasta: str, prefixo: str = "kpi_",
                      incluir_frota: bool = False, incluir_padronizados: bool = False) -> list[str]:
    """Exporta cada seção de KPIs como um arquivo CSV separado (UTF-8 com BOM para abrir direto no Excel)."""
    dfs = kpis_para_dataframes(kpis, incluir_frota=incluir_frota, incluir_padronizados=incluir_padronizados)
    destino = Path(pasta)
    destino.mkdir(parents=True, exist_ok=True)
    arquivos = []
    for nome, df in dfs.items():
        arq = destino / f"{prefixo}{nome}.csv"
        df.to_csv(arq, index=False, encoding="utf-8-sig")
        arquivos.append(str(arq))
    return arquivos


def exportar_pacote_padronizado(kpis: dict, pasta: str, prefixo: str = "") -> dict[str, object]:
    """Exporta o pacote completo padronizado da Etapa 1 (C13, C14, C5-P1): Excel multi-aba + CSVs individuais."""
    destino = Path(pasta)
    destino.mkdir(parents=True, exist_ok=True)
    nome_xlsx = f"{prefixo}kpis_padronizados.xlsx" if prefixo else "kpis_padronizados.xlsx"
    arq_xlsx = str(destino / nome_xlsx)
    exportar_kpis_xlsx(kpis, arq_xlsx, incluir_frota=True, incluir_padronizados=True)
    pref_csv = f"{prefixo}kpi_" if prefixo else "kpi_"
    arqs_csv = exportar_kpis_csv(kpis, str(destino / "csv"), prefixo=pref_csv,
                                 incluir_frota=True, incluir_padronizados=True)
    return {"xlsx": arq_xlsx, "csvs": arqs_csv}
