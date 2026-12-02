"""Etapa 4 (C7) — Varredura da janela de coordenação W e escopo (modo determinístico).

Cruza `janela_coordenacao_min` em (0, 15, 30, 50, 90) min com `escopo_coordenacao` ('empresa' vs 'global')
em dois regimes de terminal (`500` e `1000 t/h`), sob o Cenário Base 2025 oficial (`modo_despacho = diario`,
`partida_escalonada = nao`, `aquecimento_dias = 0`, `estocastico = False`), comparando cada ponto à
linha de base `SEM coordenação` da respectiva vazão.

Reporta:
  - Pareamentos (total, eclusas e pontes);
  - Eclusagens e travessias em pontes economizadas (absoluto e %);
  - Fila poupada (total, estruturas, eclusas, pontes, terminais — absoluto e %);
  - Tempo gasto aguardando o parceiro (total, sucesso vs expirado, e separado em eclusas vs pontes);
  - Saldo líquido de tempo nas estruturas (`fila_poupada - espera_parceiro`, total, eclusas e pontes);
  - Variação do ciclo médio (h e %).

Uso:
    python experimento_coordenacao_c7.py
    python experimento_coordenacao_c7.py --pasta-saida=saidas/etapa_4_c7 --janelas=0,15,30,50,90
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, as_completed
import os
from pathlib import Path
import sys
import time

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

from exemplo_demanda_2025 import _gpkg_mais_recente, gerar_planilha_cenario_2025
from htp import carregar_entrada, carregar_grafo, rodar_entrada
from htp.estocastico import extrair_metricas_replicacao

JANELAS_MIN_PADRAO: tuple[float, ...] = (0.0, 15.0, 30.0, 50.0, 90.0)
ESCOPOS_PADRAO: tuple[str, ...] = ("empresa", "global")
VAZOES_PADRAO: tuple[float, ...] = (500.0, 1000.0)
ESTRUTURAS_CHAVE: tuple[str, ...] = ("EST36", "EST33", "EST28", "EST22", "EST34", "EST29", "EST24", "EST21")


def extrair_decomposicao_c7(kpis: dict) -> dict:
    """Extrai métricas globais e decomposição separada entre eclusas, pontes, canais e terminais."""
    m = extrair_metricas_replicacao(kpis)
    ests = kpis.get("estruturas", {})
    terms = kpis.get("terminais", {})

    por_tipo: dict[str, list[dict]] = {"eclusa": [], "ponte": [], "canal": []}
    for d in ests.values():
        tp = str(d.get("tipo", ""))
        if tp in por_tipo:
            por_tipo[tp].append(d)

    def soma(tp: str, campo: str) -> float:
        return float(sum(float(d.get(campo, 0.0)) for d in por_tipo[tp]))

    det_est = {}
    for eid, d in ests.items():
        det_est[eid] = {
            "nome": d.get("nome", eid),
            "tipo": d.get("tipo", ""),
            "pareamentos": int(d.get("pareamentos", 0)),
            "eclusagens": int(d.get("eclusagens", 0)),
            "eclusagens_vazias": int(d.get("eclusagens_vazias", 0)),
            "travessias": int(d.get("travessias", 0)),
            "travessias_vazias": int(d.get("travessias_vazias", 0)),
            "fila_h": float(d.get("espera_fila_total_s", 0.0)) / 3600.0,
            "espera_parceiro_sucesso_h": float(d.get("espera_parceiro_sucesso_s", 0.0)) / 3600.0,
            "espera_parceiro_expirada_h": float(d.get("espera_parceiro_expirada_s", 0.0)) / 3600.0,
            "espera_parceiro_total_h": float(d.get("espera_parceiro_total_s", 0.0)) / 3600.0,
            "utilizacao": float(d.get("utilizacao", 0.0)),
            "utilizacao_so_camara": float(d.get("utilizacao_so_camara", 0.0)),
        }

    n_esp = int(m["esperas_parceiro"])
    n_exp = int(m["parceiros_nao_vieram"])
    return {
        "horizonte_dias": m["tempo_total_dias"],
        "ciclo_medio_h": m["tempo_ciclo_medio_h"],
        "vel_comercial_efetiva_kmh": m["vel_comercial_efetiva_media_kmh"],
        "pareamentos_total": int(m["n_pareamentos"]),
        "pareamentos_eclusas": int(soma("eclusa", "pareamentos")),
        "pareamentos_pontes": int(soma("ponte", "pareamentos")),
        "pareamentos_canais": int(soma("canal", "pareamentos")),
        "eclusagens_total": int(m["total_eclusagens"]),
        "eclusagens_vazias": int(m["total_eclusagens_vazias"]),
        "travessias_pontes": int(soma("ponte", "travessias")),
        "travessias_vazias_pontes": int(soma("ponte", "travessias_vazias")),
        "travessias_canais": int(soma("canal", "travessias")),
        "eclusagens_economizadas_pares": int(m["eclusagens_economizadas_pares"]),
        "travessias_economizadas_pares": int(m["travessias_economizadas_pares"]),
        "esperas_parceiro": n_esp,
        "parceiros_nao_vieram": n_exp,
        "taxa_expiracao_pct": (n_exp / n_esp) if n_esp > 0 else 0.0,
        "espera_parceiro_total_h": m["espera_parceiro_total_h"],
        "espera_parceiro_sucesso_h": m["espera_parceiro_sucesso_h"],
        "espera_parceiro_expirada_h": m["espera_parceiro_expirada_h"],
        "espera_parceiro_eclusas_h": soma("eclusa", "espera_parceiro_total_s") / 3600.0,
        "espera_parceiro_sucesso_eclusas_h": soma("eclusa", "espera_parceiro_sucesso_s") / 3600.0,
        "espera_parceiro_expirada_eclusas_h": soma("eclusa", "espera_parceiro_expirada_s") / 3600.0,
        "espera_parceiro_pontes_h": soma("ponte", "espera_parceiro_total_s") / 3600.0,
        "espera_parceiro_sucesso_pontes_h": soma("ponte", "espera_parceiro_sucesso_s") / 3600.0,
        "espera_parceiro_expirada_pontes_h": soma("ponte", "espera_parceiro_expirada_s") / 3600.0,
        "fila_eclusas_h": soma("eclusa", "espera_fila_total_s") / 3600.0,
        "fila_pontes_h": soma("ponte", "espera_fila_total_s") / 3600.0,
        "fila_canais_h": soma("canal", "espera_fila_total_s") / 3600.0,
        "fila_estruturas_h": m["fila_estruturas_h"],
        "fila_terminais_h": m["fila_terminais_h"],
        "fila_total_h": m["fila_total_h"],
        "util_est36": float(ests.get("EST36", {}).get("utilizacao", 0.0)),
        "util_so_camara_est36": float(ests.get("EST36", {}).get("utilizacao_so_camara", 0.0)),
        "util_berco_sao_simao": float(terms.get("EST74", {}).get("utilizacao_bercos", 0.0)),
        "util_berco_pederneiras": float(terms.get("EST17", {}).get("utilizacao_bercos", 0.0)),
        "_estruturas": det_est,
    }


def _worker(tarefa: tuple) -> tuple[tuple, dict, float]:
    vazao, coord, escopo, w_min, xlsx, gpkg = tarefa
    t0 = time.time()
    grafo = carregar_grafo(gpkg)
    ent = carregar_entrada(xlsx, grafo)
    for cfg in ent.terminais.values():
        cfg.vazao_t_h = float(vazao)
    ent.estocastico.vazao_terminais.clear()
    ent.parametros.escopo_coordenacao = escopo
    ent.parametros.janela_coordenacao_s = float(w_min) * 60.0
    ctx = rodar_entrada(grafo, ent, coordenacao=coord, estocastico=False)
    dec = extrair_decomposicao_c7(ctx.kpis())
    return (float(vazao), bool(coord), escopo, float(w_min)), dec, time.time() - t0


def _pct(delta: float, ref: float) -> float:
    return (delta / ref) if abs(ref) > 1e-12 else 0.0


def consolidar_c7(resultados: dict[tuple, dict], tempos: dict[tuple, float]) -> dict[str, pd.DataFrame]:
    refs = {k[0]: v for k, v in resultados.items() if not k[1]}
    linhas_ref = [
        {"vazao_t_h": v, **{c: val for c, val in d.items() if not c.startswith("_")},
         "tempo_exec_s": tempos.get((v, False, "sem", 0.0), 0.0)}
        for v, d in sorted(refs.items())
    ]

    linhas_res, linhas_dec, linhas_est = [], [], []
    for (vazao, coord, escopo, w_min), d in sorted(resultados.items()):
        if not coord:
            continue
        r0 = refs[vazao]
        ecl_econ = r0["eclusagens_total"] - d["eclusagens_total"]
        trav_p_econ = r0["travessias_pontes"] - d["travessias_pontes"]
        fila_ecl_poup = r0["fila_eclusas_h"] - d["fila_eclusas_h"]
        fila_pon_poup = r0["fila_pontes_h"] - d["fila_pontes_h"]
        fila_est_poup = r0["fila_estruturas_h"] - d["fila_estruturas_h"]
        fila_ter_poup = r0["fila_terminais_h"] - d["fila_terminais_h"]
        fila_tot_poup = r0["fila_total_h"] - d["fila_total_h"]
        var_ciclo_h = d["ciclo_medio_h"] - r0["ciclo_medio_h"]

        saldo_ecl_h = fila_ecl_poup - d["espera_parceiro_eclusas_h"]
        saldo_pon_h = fila_pon_poup - d["espera_parceiro_pontes_h"]
        saldo_est_h = fila_est_poup - d["espera_parceiro_total_h"]

        linhas_res.append({
            "vazao_t_h": vazao,
            "escopo": escopo,
            "janela_w_min": w_min,
            "horizonte_dias": d["horizonte_dias"],
            "ciclo_sem_h": r0["ciclo_medio_h"],
            "ciclo_medio_h": d["ciclo_medio_h"],
            "variacao_ciclo_h": var_ciclo_h,
            "variacao_ciclo_pct": _pct(var_ciclo_h, r0["ciclo_medio_h"]),
            "pareamentos_total": d["pareamentos_total"],
            "pareamentos_eclusas": d["pareamentos_eclusas"],
            "pareamentos_pontes": d["pareamentos_pontes"],
            "eclusagens_economizadas": ecl_econ,
            "eclusagens_economizadas_pct": _pct(ecl_econ, r0["eclusagens_total"]),
            "eclusagens_economizadas_pares": d["eclusagens_economizadas_pares"],
            "travessias_pontes_economizadas": trav_p_econ,
            "travessias_pontes_economizadas_pct": _pct(trav_p_econ, r0["travessias_pontes"]),
            "travessias_economizadas_pares": d["travessias_economizadas_pares"],
            "fila_total_sem_h": r0["fila_total_h"],
            "fila_total_h": d["fila_total_h"],
            "fila_total_poupada_h": fila_tot_poup,
            "fila_total_poupada_pct": _pct(fila_tot_poup, r0["fila_total_h"]),
            "fila_estruturas_poupada_h": fila_est_poup,
            "fila_estruturas_poupada_pct": _pct(fila_est_poup, r0["fila_estruturas_h"]),
            "fila_eclusas_poupada_h": fila_ecl_poup,
            "fila_eclusas_poupada_pct": _pct(fila_ecl_poup, r0["fila_eclusas_h"]),
            "fila_pontes_poupada_h": fila_pon_poup,
            "fila_pontes_poupada_pct": _pct(fila_pon_poup, r0["fila_pontes_h"]),
            "fila_terminais_poupada_h": fila_ter_poup,
            "esperas_parceiro": d["esperas_parceiro"],
            "parceiros_nao_vieram": d["parceiros_nao_vieram"],
            "taxa_expiracao_pct": d["taxa_expiracao_pct"],
            "espera_parceiro_total_h": d["espera_parceiro_total_h"],
            "espera_parceiro_sucesso_h": d["espera_parceiro_sucesso_h"],
            "espera_parceiro_expirada_h": d["espera_parceiro_expirada_h"],
            "espera_parceiro_eclusas_h": d["espera_parceiro_eclusas_h"],
            "espera_parceiro_pontes_h": d["espera_parceiro_pontes_h"],
            "saldo_liquido_estruturas_h": saldo_est_h,
            "saldo_liquido_eclusas_h": saldo_ecl_h,
            "saldo_liquido_pontes_h": saldo_pon_h,
            "util_est36": d["util_est36"],
            "util_so_camara_est36": d["util_so_camara_est36"],
            "util_berco_sao_simao": d["util_berco_sao_simao"],
            "tempo_exec_s": tempos.get((vazao, coord, escopo, w_min), 0.0),
        })

        for classe, n_par, pas_econ, pas_pares, f_sem, f_com, f_poup, esp_tot, esp_suc, esp_exp, saldo in (
            ("eclusas", d["pareamentos_eclusas"], ecl_econ, d["eclusagens_economizadas_pares"],
             r0["fila_eclusas_h"], d["fila_eclusas_h"], fila_ecl_poup,
             d["espera_parceiro_eclusas_h"], d["espera_parceiro_sucesso_eclusas_h"],
             d["espera_parceiro_expirada_eclusas_h"], saldo_ecl_h),
            ("pontes", d["pareamentos_pontes"], trav_p_econ, d["travessias_economizadas_pares"],
             r0["fila_pontes_h"], d["fila_pontes_h"], fila_pon_poup,
             d["espera_parceiro_pontes_h"], d["espera_parceiro_sucesso_pontes_h"],
             d["espera_parceiro_expirada_pontes_h"], saldo_pon_h),
        ):
            linhas_dec.append({
                "vazao_t_h": vazao, "escopo": escopo, "janela_w_min": w_min, "classe": classe,
                "pareamentos": n_par, "passagens_economizadas_liquido": pas_econ,
                "passagens_economizadas_nos_pares": pas_pares,
                "fila_sem_h": f_sem, "fila_com_h": f_com, "fila_poupada_h": f_poup,
                "fila_poupada_pct": _pct(f_poup, f_sem),
                "espera_parceiro_total_h": esp_tot, "espera_parceiro_sucesso_h": esp_suc,
                "espera_parceiro_expirada_h": esp_exp, "saldo_liquido_h": saldo,
            })

        for eid in ESTRUTURAS_CHAVE:
            if eid not in d["_estruturas"]:
                continue
            es = d["_estruturas"][eid]
            es0 = r0["_estruturas"].get(eid, {})
            f_p = float(es0.get("fila_h", 0.0)) - es["fila_h"]
            linhas_est.append({
                "vazao_t_h": vazao, "escopo": escopo, "janela_w_min": w_min,
                "estrutura_id": eid, "nome": es["nome"], "tipo": es["tipo"],
                "pareamentos": es["pareamentos"],
                "eclusagens_economizadas": int(es0.get("eclusagens", 0)) - es["eclusagens"],
                "travessias_economizadas": int(es0.get("travessias", 0)) - es["travessias"],
                "fila_sem_h": float(es0.get("fila_h", 0.0)), "fila_com_h": es["fila_h"],
                "fila_poupada_h": f_p,
                "espera_parceiro_total_h": es["espera_parceiro_total_h"],
                "espera_parceiro_expirada_h": es["espera_parceiro_expirada_h"],
                "saldo_liquido_h": f_p - es["espera_parceiro_total_h"],
                "utilizacao": es["utilizacao"],
            })

    meta = pd.DataFrame([
        {"parametro": "modo_despacho", "valor": "diario"},
        {"parametro": "partida_escalonada", "valor": "nao"},
        {"parametro": "aquecimento_dias", "valor": 0},
        {"parametro": "estocastico", "valor": "nao (determinístico)"},
        {"parametro": "janelas_w_min", "valor": ",".join(str(int(x)) for x in sorted({r["janela_w_min"] for r in linhas_res}))},
        {"parametro": "vazoes_t_h", "valor": ",".join(str(int(x)) for x in sorted(refs))},
    ])
    return {
        "resumo": pd.DataFrame(linhas_res),
        "decomposicao_ecl_pontes": pd.DataFrame(linhas_dec),
        "por_estrutura": pd.DataFrame(linhas_est),
        "referencia_sem_coord": pd.DataFrame(linhas_ref),
        "metadados": meta,
    }


def gerar_graficos_c7(dfs: dict[str, pd.DataFrame], pasta: Path) -> list[str]:
    df = dfs["resumo"]
    estilos = {
        (500.0, "empresa"): ("#1f77b4", "o", "-", "500 t/h — empresa"),
        (500.0, "global"): ("#1f77b4", "s", "--", "500 t/h — global"),
        (1000.0, "empresa"): ("#d62728", "o", "-", "1.000 t/h — empresa"),
        (1000.0, "global"): ("#d62728", "s", "--", "1.000 t/h — global"),
    }

    # Figura 1: 6 painéis das curvas em função de W
    fig, ax = plt.subplots(2, 3, figsize=(17.5, 9.2))
    paineis = (
        (ax[0][0], "pareamentos_total", "(a) Pareamentos realizados", "nº de pares/ano", None),
        (ax[0][1], "eclusagens_economizadas", "(b) Eclusagens economizadas (SEM − COM)", "eclusagens/ano", 0),
        (ax[0][2], "fila_estruturas_poupada_h", "(c) Fila poupada nas estruturas (SEM − COM)", "h/ano", 0),
        (ax[1][0], "espera_parceiro_total_h", "(d) Custo: tempo aguardando parceiro", "h/ano", 0),
        (ax[1][1], "saldo_liquido_estruturas_h", "(e) Saldo líquido (fila poupada − espera parceiro)", "h/ano", 0),
        (ax[1][2], "variacao_ciclo_h", "(f) Variação do ciclo médio (COM − SEM)", "h/viagem", 0),
    )
    for a, col, tit, ylab, ref in paineis:
        for (v, esc), (cor, mk, ls, lbl) in estilos.items():
            sub = df[(df["vazao_t_h"] == v) & (df["escopo"] == esc)].sort_values("janela_w_min")
            if len(sub):
                a.plot(sub["janela_w_min"], sub[col], color=cor, marker=mk, ls=ls, lw=1.8, label=lbl)
        if ref is not None:
            a.axhline(ref, color="black", ls=":", lw=1)
        a.axvline(50, color="green", ls=":", lw=1, alpha=0.6)
        a.set_title(tit); a.set_xlabel("janela W (min)"); a.set_ylabel(ylab); a.grid(alpha=0.3)
    ax[0][0].legend(fontsize=8)
    fig.suptitle("C7 — Sensibilidade à janela de coordenação W e escopo (cenário base diário determinístico)")
    fig.tight_layout()
    arq1 = pasta / "c7_curvas_janela_w.png"
    fig.savefig(arq1, dpi=150)
    plt.close(fig)

    # Figura 2: Decomposição Eclusas vs Pontes (fila poupada vs espera parceiro)
    fig2, axes = plt.subplots(2, 2, figsize=(15, 8.8), sharey=False)
    for iv, vazao in enumerate(sorted(df["vazao_t_h"].unique())):
        for ie, esc in enumerate(("empresa", "global")):
            if iv >= 2:
                break
            a = axes[iv][ie]
            sub = df[(df["vazao_t_h"] == vazao) & (df["escopo"] == esc)].sort_values("janela_w_min")
            ws = list(sub["janela_w_min"])
            x = list(range(len(ws)))
            w = 0.25
            a.bar([i - w for i in x], sub["fila_eclusas_poupada_h"], width=w, color="#1f77b4", label="Fila poupada — Eclusas")
            a.bar(x, sub["fila_pontes_poupada_h"], width=w, color="#2ca02c", label="Fila poupada — Pontes")
            a.bar([i + w for i in x], -sub["espera_parceiro_total_h"], width=w, color="#ff7f0e", label="− Espera parceiro (custo)")
            a.plot(x, sub["saldo_liquido_estruturas_h"], "ko--", lw=1.5, label="Saldo líquido estruturas")
            a.axhline(0, color="black", lw=0.9)
            a.set_xticks(x, [f"{int(v)} min" for v in ws])
            a.set_ylabel("horas acumuladas no ano (h)")
            a.set_title(f"Vazão {int(vazao)} t/h — escopo {esc}")
            a.grid(axis="y", alpha=0.3)
    axes[0][0].legend(fontsize=8)
    fig2.suptitle("C7 — Decomposição Eclusas vs. Pontes e custo de espera pelo parceiro")
    fig2.tight_layout()
    arq2 = pasta / "c7_decomposicao_eclusas_pontes.png"
    fig2.savefig(arq2, dpi=150)
    plt.close(fig2)
    return [str(arq1), str(arq2)]


def rodar(
    janelas_min: tuple[float, ...] = JANELAS_MIN_PADRAO,
    escopos: tuple[str, ...] = ESCOPOS_PADRAO,
    vazoes: tuple[float, ...] = VAZOES_PADRAO,
    paralelo: bool = True,
    pasta_saida: str = "saidas/etapa_4_c7",
) -> dict:
    pasta = Path(pasta_saida)
    pasta.mkdir(parents=True, exist_ok=True)
    gpkg = _gpkg_mais_recente()
    xlsx = str(pasta / "entrada_c7_2025.xlsx")
    gerar_planilha_cenario_2025(xlsx, carregar_grafo(gpkg), meses=None)

    tarefas = []
    for v in vazoes:
        tarefas.append((float(v), False, "sem", 0.0, xlsx, gpkg))
        for esc in escopos:
            for w in janelas_min:
                tarefas.append((float(v), True, esc, float(w), xlsx, gpkg))

    print(f"=== C7 — {len(tarefas)} simulações determinísticas (W={list(map(int, janelas_min))}, "
          f"escopos={list(escopos)}, vazões={list(map(int, vazoes))}) ===", flush=True)
    resultados, tempos = {}, {}
    if paralelo:
        with ProcessPoolExecutor(max_workers=max(1, min(len(tarefas), os.cpu_count() or 2))) as ex:
            futs = [ex.submit(_worker, t) for t in tarefas]
            for k, f in enumerate(as_completed(futs), start=1):
                ch, dec, dur = f.result()
                resultados[ch] = dec
                tempos[ch] = dur
                v, coord, esc, w = ch
                rot = "SEM coord" if not coord else f"{esc:<7} W={int(w):2d}m"
                print(f"  [{k:2d}/{len(tarefas)}] {int(v):4d} t/h | {rot} ({dur:5.1f}s) | "
                      f"pares={dec['pareamentos_total']:3d} (ecl={dec['pareamentos_eclusas']:3d}, pon={dec['pareamentos_pontes']:2d}) | "
                      f"esp_parc={dec['espera_parceiro_total_h']:5.1f}h", flush=True)
    else:
        for k, t in enumerate(tarefas, start=1):
            ch, dec, dur = _worker(t)
            resultados[ch] = dec
            tempos[ch] = dur

    dfs = consolidar_c7(resultados, tempos)
    arq_xlsx = pasta / "coordenacao_c7_2025.xlsx"
    with pd.ExcelWriter(arq_xlsx, engine="openpyxl") as w:
        for aba, df in dfs.items():
            df.to_excel(w, sheet_name=aba[:31], index=False)
    (pasta / "csv").mkdir(exist_ok=True)
    for aba, df in dfs.items():
        df.to_csv(pasta / "csv" / f"c7_{aba}.csv", index=False, encoding="utf-8-sig")
    grafs = gerar_graficos_c7(dfs, pasta)
    print(f"\nExcel: {arq_xlsx}")
    for g in grafs:
        print(f"Gráfico: {g}")
    return {"dfs": dfs, "xlsx": str(arq_xlsx), "graficos": grafs}


if __name__ == "__main__":
    _arg = lambda k, d: next((a.split("=", 1)[1] for a in sys.argv if a.startswith(f"--{k}=")), d)
    js = tuple(float(x) for x in str(_arg("janelas", ",".join(str(int(x)) for x in JANELAS_MIN_PADRAO))).split(","))
    vs = tuple(float(x) for x in str(_arg("vazoes", ",".join(str(int(x)) for x in VAZOES_PADRAO))).split(","))
    rodar(janelas_min=js, vazoes=vs, paralelo="--sequencial" not in sys.argv,
          pasta_saida=_arg("pasta-saida", "saidas/etapa_4_c7"))
