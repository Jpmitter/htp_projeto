"""Etapa 4 (C3) — Demanda escalada (cenário de expansão) com e sem carga de retorno (30%).

Multiplica a matriz mensal de 2025 por (1.0, 1.25, 1.5, 2.0, 3.0) preservando a sazonalidade fev–dez,
com terminais desestrangulados (`1.500 t/h`), sob o cenário base oficial (`diario`, `partida_escalonada = nao`,
`aquecimento = 0`, `W = 30 min`, `escopo = empresa`, modo determinístico), em duas famílias:
  - `0%` de carga de retorno (unidirecional São Simão -> Pederneiras);
  - `30%` de carga de retorno (Pederneiras -> São Simão, voltando com a mesma formação de barcaças da ida).

Para cada ponto, determina por busca determinística a menor frota que zera o backlog até o dia 334
(`folga_dias = 334 + ciclo_medio_h/24 - horizonte_dias >= 0`), respeitando teto `N_max = 45` para
detectar saturação estrutural das eclusas (onde nem aumentando a frota o backlog desaparece).

Uso:
    python experimento_expansao_c3.py
    python experimento_expansao_c3.py --pasta-saida=saidas/etapa_4_c3 --vazao=1500
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, as_completed
import os
from pathlib import Path
import sys
import time
from typing import Optional

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

from exemplo_demanda_2025 import _gpkg_mais_recente
from experimento_frota_c4 import DIAS_ANO_OPERACAO, gerar_planilha_frota
from htp import carregar_entrada, carregar_grafo, ler_demanda_hidrovia_xlsx, preencher_aba_demanda, rodar_entrada
from htp.estocastico import extrair_metricas_replicacao

MULTIPLOS_PADRAO: tuple[float, ...] = (1.0, 1.25, 1.5, 2.0, 3.0)
RETORNOS_PADRAO: tuple[float, ...] = (0.0, 0.30)
VAZAO_PADRAO_TH: float = 1500.0
N_MIN_FROTA: int = 6
N_MAX_FROTA: int = 45
ECLUSAS_CHAVE: tuple[tuple[str, str], ...] = (
    ("EST36", "Nova Avanhandava"),
    ("EST33", "Promissao"),
    ("EST22", "Bariri"),
    ("EST28", "Ibitinga"),
)


def montar_demanda_escalada(mult: float, pct_retorno: float = 0.0) -> list[dict]:
    """Escala a matriz mensal 2025 (fev–dez) por `mult` e opcionalmente inclui `pct_retorno` no sentido inverso."""
    dados = ler_demanda_hidrovia_xlsx("Demanda/CARGA-HIDROVIA-TIETE-2025-jan-dez.xlsx")
    linhas: list[dict] = []
    por_mes: dict[int, float] = {}
    for mes, prod, vol in dados:
        v_esc = round(vol * float(mult), 4)
        por_mes[mes] = por_mes.get(mes, 0.0) + v_esc
        linhas.append({
            "mes": mes,
            "origem": "Terminal LDC Sao Simao",
            "destino": "Terminal LDC Pederneiras",
            "produto": prod,
            "volume_t": v_esc,
            "empresa": None,
            "observacao": f"C3 {mult:.2f}x (ida)",
        })
    if pct_retorno > 0.0:
        for mes, vol_mes in sorted(por_mes.items()):
            v_ret = round(vol_mes * float(pct_retorno), 4)
            if v_ret > 0.0:
                linhas.append({
                    "mes": mes,
                    "origem": "Terminal LDC Pederneiras",
                    "destino": "Terminal LDC Sao Simao",
                    "produto": f"Retorno_{int(round(pct_retorno * 100))}pct",
                    "volume_t": v_ret,
                    "empresa": None,
                    "observacao": f"C3 {mult:.2f}x (retorno {pct_retorno:.0%})",
                })
    return linhas


def _simular_ponto(grafo, pasta_tmp: Path, mult: float, pct_retorno: float, vazao_t_h: float,
                   n_comboios: int, linhas_demanda: list[dict]) -> dict:
    t0 = time.time()
    arq = pasta_tmp / f"c3_m{int(round(mult * 100))}_r{int(round(pct_retorno * 100))}_n{n_comboios:02d}.xlsx"
    gerar_planilha_frota(str(arq), grafo, n_comboios)
    preencher_aba_demanda(str(arq), linhas_demanda)
    ent = carregar_entrada(str(arq), grafo)
    for cfg in ent.terminais.values():
        cfg.vazao_t_h = float(vazao_t_h)
    ent.estocastico.vazao_terminais.clear()
    ctx = rodar_entrada(grafo, ent, coordenacao=True, estocastico=False)
    k = ctx.kpis()
    m = extrair_metricas_replicacao(k)
    prazo_d = DIAS_ANO_OPERACAO + m["tempo_ciclo_medio_h"] / 24.0
    folga_d = prazo_d - m["tempo_total_dias"]
    util_frota = (m["n_viagens"] * m["tempo_ciclo_medio_h"]) / (n_comboios * m["tempo_total_h"]) if m["tempo_total_h"] > 0 else 0.0
    vol_tot_mt = m["volume_entregue_t"] / 1e6
    cap_334d_mt = vol_tot_mt * min(1.0, DIAS_ANO_OPERACAO / max(1e-6, m["tempo_total_dias"] - m["tempo_ciclo_medio_h"] / 24.0))

    ests = k.get("estruturas", {})
    terms = k.get("terminais", {})
    um_ecl = k.get("utilizacao_mensal", {}).get("eclusas", [])
    um_term = k.get("utilizacao_mensal", {}).get("terminais", [])

    eclusas_det = {}
    for eid, nome in ECLUSAS_CHAVE:
        d_e = ests.get(eid, {})
        mensais = [r for r in um_ecl if r["estrutura_id"] == eid]
        ago = next((float(r["utilizacao"]) for r in mensais if int(r["mes"]) == 8), 0.0)
        pico_r = max(mensais, key=lambda r: float(r["utilizacao"]), default=None)
        eclusas_det[eid] = {
            "nome": d_e.get("nome", nome),
            "utilizacao_anual": float(d_e.get("utilizacao", 0.0)),
            "utilizacao_so_camara": float(d_e.get("utilizacao_so_camara", 0.0)),
            "utilizacao_ago": ago,
            "utilizacao_pico_max": float(pico_r["utilizacao"]) if pico_r else 0.0,
            "mes_pico": int(pico_r["mes"]) if pico_r else 0,
            "fila_h": float(d_e.get("espera_fila_total_s", 0.0)) / 3600.0,
        }

    terms_det = {}
    for tid in ("EST74", "EST17"):
        d_t = terms.get(tid, {})
        mensais_t = [r for r in um_term if r["estrutura_id"] == tid]
        ago_t = max((float(r["utilizacao_berco"]) for r in mensais_t if int(r["mes"]) == 8), default=0.0)
        terms_det[tid] = {
            "nome": d_t.get("nome", tid),
            "utilizacao_bercos": float(d_t.get("utilizacao_bercos", 0.0)),
            "utilizacao_ago": ago_t,
            "fila_h": float(d_t.get("espera_fila_total_s", 0.0)) / 3600.0,
        }

    vol_ida_t = sum(l["volume_t"] for l in linhas_demanda if "Sao Simao" in l["origem"])
    vol_ret_t = sum(l["volume_t"] for l in linhas_demanda if "Pederneiras" in l["origem"])
    return {
        "mult": float(mult),
        "pct_retorno": float(pct_retorno),
        "n_comboios": int(n_comboios),
        "vazao_t_h": float(vazao_t_h),
        "volume_ida_mt": vol_ida_t / 1e6,
        "volume_retorno_mt": vol_ret_t / 1e6,
        "volume_total_mt": vol_tot_mt,
        "pct_entregue": m["pct_entregue"],
        "horizonte_dias": m["tempo_total_dias"],
        "prazo_dias": prazo_d,
        "folga_dias": folga_d,
        "sem_backlog": bool(folga_d >= 0.0 and m["pct_entregue"] >= 0.9999),
        "capacidade_efetiva_334d_mt": cap_334d_mt,
        "ciclo_medio_h": m["tempo_ciclo_medio_h"],
        "utilizacao_frota": util_frota,
        "fila_eclusas_h": m["fila_eclusas_h"],
        "fila_terminais_h": m["fila_terminais_h"],
        "fila_total_h": m["fila_total_h"],
        "eclusagens": int(m["total_eclusagens"]),
        "pareamentos": int(m["n_pareamentos"]),
        "eclusas": eclusas_det,
        "terminais": terms_det,
        "tempo_exec_s": time.time() - t0,
    }


def _worker_cenario(tarefa: tuple) -> tuple[tuple[float, float], dict, list[dict]]:
    mult, pct_retorno, vazao_t_h, gpkg, pasta_tmp_str = tarefa
    grafo = carregar_grafo(gpkg)
    pasta_tmp = Path(pasta_tmp_str)
    linhas = montar_demanda_escalada(mult, pct_retorno)
    cache: dict[int, dict] = {}
    historico: list[dict] = []

    def avaliar(n: int) -> dict:
        if n not in cache:
            r = _simular_ponto(grafo, pasta_tmp, mult, pct_retorno, vazao_t_h, n, linhas)
            cache[n] = r
            historico.append(r)
            print(f"  [C3 {mult:.2f}x | ret={pct_retorno:.0%} | N={n:2d}] "
                  f"horiz={r['horizonte_dias']:5.1f}d (folga={r['folga_dias']:+6.1f}d) | "
                  f"EST36={r['eclusas']['EST36']['utilizacao_anual']:.1%} (ago={r['eclusas']['EST36']['utilizacao_ago']:.1%}) | "
                  f"{r['tempo_exec_s']:.0f}s", flush=True)
        return cache[n]

    n_chute = max(N_MIN_FROTA, min(N_MAX_FROTA, int(round(9.0 * mult * (1.0 + 0.30 * pct_retorno)))))
    r0 = avaliar(n_chute)

    if r0["sem_backlog"]:
        hi = n_chute
        lo = N_MIN_FROTA - 1
        n_cur = hi - 1
        while n_cur >= N_MIN_FROTA:
            rc = avaliar(n_cur)
            if rc["sem_backlog"]:
                hi = n_cur
                n_cur -= 1
            else:
                lo = n_cur
                break
        escolhido = dict(cache[hi], saturacao_estrutural=False)
    else:
        lo = n_chute
        hi: Optional[int] = None
        passo = 4
        n_cur = min(N_MAX_FROTA, lo + passo)
        melhor_horiz = r0["horizonte_dias"]
        while True:
            rc = avaliar(n_cur)
            if rc["sem_backlog"]:
                hi = n_cur
                break
            # Se aumentar a frota não encurtou o horizonte em >= 1 dia, há saturação estrutural das eclusas
            if n_cur >= N_MAX_FROTA or (melhor_horiz - rc["horizonte_dias"] < 1.0 and n_cur >= lo + 6):
                break
            melhor_horiz = min(melhor_horiz, rc["horizonte_dias"])
            lo = n_cur
            passo = min(8, passo + 2)
            n_cur = min(N_MAX_FROTA, lo + passo)

        if hi is not None:
            while hi - lo > 1:
                meio = (lo + hi) // 2
                rm = avaliar(meio)
                if rm["sem_backlog"]:
                    hi = meio
                else:
                    lo = meio
            escolhido = dict(cache[hi], saturacao_estrutural=False)
        else:
            # Saturação estrutural: escolhe o menor N dentre os testados com horizonte próximo do mínimo atingido
            melhor = min(cache.values(), key=lambda x: (x["horizonte_dias"], x["n_comboios"]))
            escolhido = dict(melhor, saturacao_estrutural=True)

    return (float(mult), float(pct_retorno)), escolhido, historico


def calcular_limiar_70pct(df_res: pd.DataFrame) -> pd.DataFrame:
    """Calcula a tonelagem exata (Mt/ano) em que EST36 ultrapassa 70% (média anual e pico de agosto)."""
    linhas = []
    for pct_ret in sorted(df_res["pct_retorno"].unique()):
        sub = df_res[df_res["pct_retorno"] == pct_ret].sort_values("volume_total_mt").reset_index(drop=True)
        for col, rot in (("util_est36_anual", "EST36 média anual"), ("util_est36_ago", "EST36 pico de agosto")):
            ton_interp: Optional[float] = None
            mult_primeiro: Optional[float] = None
            vol_primeiro: Optional[float] = None
            for i in range(len(sub)):
                u = float(sub.loc[i, col])
                if u >= 0.70:
                    mult_primeiro = float(sub.loc[i, "mult"])
                    vol_primeiro = float(sub.loc[i, "volume_total_mt"])
                    if i > 0:
                        u0, u1 = float(sub.loc[i - 1, col]), u
                        v0, v1 = float(sub.loc[i - 1, "volume_total_mt"]), vol_primeiro
                        ton_interp = v0 + (0.70 - u0) * (v1 - v0) / max(1e-9, u1 - u0)
                    else:
                        ton_interp = vol_primeiro
                    break
            linhas.append({
                "pct_retorno": pct_ret,
                "metrica": rot,
                "limiar": 0.70,
                "tonelagem_cruzamento_70pct_mt": ton_interp,
                "primeiro_mult_acima_70pct": mult_primeiro,
                "primeiro_vol_simulado_acima_70pct_mt": vol_primeiro,
            })
    return pd.DataFrame(linhas)


def consolidar_c3(escolhidos: dict[tuple[float, float], dict], historicos: list[dict], vazao_t_h: float) -> dict[str, pd.DataFrame]:
    linhas_res, linhas_ecl, linhas_term, linhas_busca = [], [], [], []
    for (_, _), r in sorted(escolhidos.items()):
        e36, e33, e22, e28 = r["eclusas"]["EST36"], r["eclusas"]["EST33"], r["eclusas"]["EST22"], r["eclusas"]["EST28"]
        t74, t17 = r["terminais"]["EST74"], r["terminais"]["EST17"]
        linhas_res.append({
            "mult": r["mult"],
            "pct_retorno": r["pct_retorno"],
            "volume_ida_mt": r["volume_ida_mt"],
            "volume_retorno_mt": r["volume_retorno_mt"],
            "volume_total_mt": r["volume_total_mt"],
            "frota_minima": r["n_comboios"],
            "sem_backlog": r["sem_backlog"],
            "saturacao_estrutural": r["saturacao_estrutural"],
            "horizonte_dias": r["horizonte_dias"],
            "folga_dias": r["folga_dias"],
            "capacidade_efetiva_334d_mt": r["capacidade_efetiva_334d_mt"],
            "ciclo_medio_h": r["ciclo_medio_h"],
            "utilizacao_frota": r["utilizacao_frota"],
            "util_est36_anual": e36["utilizacao_anual"],
            "util_est36_so_camara": e36["utilizacao_so_camara"],
            "util_est36_ago": e36["utilizacao_ago"],
            "util_est33_anual": e33["utilizacao_anual"],
            "util_est33_ago": e33["utilizacao_ago"],
            "util_est22_anual": e22["utilizacao_anual"],
            "util_est22_ago": e22["utilizacao_ago"],
            "util_est28_anual": e28["utilizacao_anual"],
            "util_est28_ago": e28["utilizacao_ago"],
            "util_berco_sao_simao": t74["utilizacao_bercos"],
            "util_berco_pederneiras": t17["utilizacao_bercos"],
            "fila_eclusas_h": r["fila_eclusas_h"],
            "fila_terminais_h": r["fila_terminais_h"],
            "fila_total_h": r["fila_total_h"],
            "eclusagens": r["eclusagens"],
            "pareamentos": r["pareamentos"],
        })
        for eid, _ in ECLUSAS_CHAVE:
            de = r["eclusas"][eid]
            linhas_ecl.append({
                "mult": r["mult"], "pct_retorno": r["pct_retorno"], "volume_total_mt": r["volume_total_mt"],
                "frota_minima": r["n_comboios"], "estrutura_id": eid, **de,
            })
        for tid in ("EST74", "EST17"):
            dt = r["terminais"][tid]
            linhas_term.append({
                "mult": r["mult"], "pct_retorno": r["pct_retorno"], "volume_total_mt": r["volume_total_mt"],
                "frota_minima": r["n_comboios"], "estrutura_id": tid, **dt,
            })

    for h in sorted(historicos, key=lambda x: (x["pct_retorno"], x["mult"], x["n_comboios"])):
        linhas_busca.append({
            "mult": h["mult"], "pct_retorno": h["pct_retorno"], "n_comboios": h["n_comboios"],
            "volume_total_mt": h["volume_total_mt"], "horizonte_dias": h["horizonte_dias"],
            "folga_dias": h["folga_dias"], "sem_backlog": h["sem_backlog"],
            "ciclo_medio_h": h["ciclo_medio_h"],
            "util_est36_anual": h["eclusas"]["EST36"]["utilizacao_anual"],
            "util_est36_ago": h["eclusas"]["EST36"]["utilizacao_ago"],
            "fila_eclusas_h": h["fila_eclusas_h"],
            "tempo_exec_s": h["tempo_exec_s"],
        })

    df_res = pd.DataFrame(linhas_res)
    df_lim = calcular_limiar_70pct(df_res)
    meta = pd.DataFrame([
        {"parametro": "modo_despacho", "valor": "diario"},
        {"parametro": "partida_escalonada", "valor": "nao"},
        {"parametro": "aquecimento_dias", "valor": 0},
        {"parametro": "janela_coordenacao_min", "valor": 30},
        {"parametro": "escopo_coordenacao", "valor": "empresa"},
        {"parametro": "vazao_terminais_t_h", "valor": vazao_t_h},
        {"parametro": "estocastico", "valor": "nao (determinístico)"},
    ])
    return {
        "resumo_expansao": df_res,
        "limiar_70pct": df_lim,
        "eclusas_anual_e_pico_ago": pd.DataFrame(linhas_ecl),
        "terminais": pd.DataFrame(linhas_term),
        "busca_frota": pd.DataFrame(linhas_busca),
        "metadados": meta,
    }


def gerar_graficos_c3(dfs: dict[str, pd.DataFrame], pasta: Path) -> list[str]:
    df = dfs["resumo_expansao"]
    estilos = {0.0: ("#1f77b4", "o", "-", "0% retorno (unidirecional)"),
               0.30: ("#d62728", "s", "--", "30% retorno (backhaul)")}

    # Gráfico 1: Utilização anual e pico de agosto vs tonelagem com limiar 70%
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15, 5.5))
    for ret, (cor, mk, ls, lbl) in estilos.items():
        sub = df[df["pct_retorno"] == ret].sort_values("volume_total_mt")
        if not len(sub):
            continue
        ax1.plot(sub["volume_total_mt"], sub["util_est36_anual"] * 100, color=cor, marker=mk, ls=ls, lw=2,
                 label=f"EST36 (N. Avanh.) — {lbl}")
        ax1.plot(sub["volume_total_mt"], sub["util_est33_anual"] * 100, color=cor, marker="^", ls=":", lw=1.3, alpha=0.8,
                 label=f"EST33 (Promissão) — {lbl}")
        ax2.plot(sub["volume_total_mt"], sub["util_est36_ago"] * 100, color=cor, marker=mk, ls=ls, lw=2,
                 label=f"EST36 ago — {lbl}")
        ax2.plot(sub["volume_total_mt"], sub["util_est33_ago"] * 100, color=cor, marker="^", ls=":", lw=1.3, alpha=0.8,
                 label=f"EST33 ago — {lbl}")
    for ax, tit in ((ax1, "(a) Utilização média anual das eclusas"), (ax2, "(b) Utilização no pico de agosto")):
        ax.axhline(70, color="black", ls="--", lw=1.2, label="Limiar crítico 70%")
        ax.set_xlabel("volume anual movimentado (Mt/ano)")
        ax.set_ylabel("utilização da eclusa (%)")
        ax.set_title(tit); ax.grid(alpha=0.3); ax.legend(fontsize=7.5)
    fig.suptitle("C3 — Expansão de demanda (1.500 t/h, W=30 min): saturação das eclusas e limiar de 70%")
    fig.tight_layout()
    arq1 = pasta / "c3_utilizacao_eclusas_limiar70.png"
    fig.savefig(arq1, dpi=150)
    plt.close(fig)

    # Gráfico 2: Frota mínima, fila em eclusas e ciclo médio
    fig2, (b1, b2, b3) = plt.subplots(1, 3, figsize=(17, 5.2))
    for ret, (cor, mk, ls, lbl) in estilos.items():
        sub = df[df["pct_retorno"] == ret].sort_values("volume_total_mt")
        if not len(sub):
            continue
        b1.plot(sub["volume_total_mt"], sub["frota_minima"], color=cor, marker=mk, ls=ls, lw=2, label=lbl)
        b2.plot(sub["volume_total_mt"], sub["fila_eclusas_h"], color=cor, marker=mk, ls=ls, lw=2, label=lbl)
        b3.plot(sub["volume_total_mt"], sub["ciclo_medio_h"], color=cor, marker=mk, ls=ls, lw=2, label=lbl)
    b1.set_title("(a) Frota mínima / saturação"); b1.set_ylabel("nº de comboios")
    b2.set_title("(b) Fila acumulada nas eclusas"); b2.set_ylabel("horas/ano")
    b3.set_title("(c) Tempo de ciclo médio"); b3.set_ylabel("horas/viagem")
    for a in (b1, b2, b3):
        a.set_xlabel("volume anual movimentado (Mt/ano)"); a.grid(alpha=0.3); a.legend(fontsize=8)
    fig2.suptitle("C3 — Frota mínima, filas em eclusas e ciclo médio na expansão (1.500 t/h)")
    fig2.tight_layout()
    arq2 = pasta / "c3_frota_minima_e_filas.png"
    fig2.savefig(arq2, dpi=150)
    plt.close(fig2)
    return [str(arq1), str(arq2)]


def rodar(
    multiplos: tuple[float, ...] = MULTIPLOS_PADRAO,
    retornos: tuple[float, ...] = RETORNOS_PADRAO,
    vazao_t_h: float = VAZAO_PADRAO_TH,
    paralelo: bool = True,
    pasta_saida: str = "saidas/etapa_4_c3",
) -> dict:
    pasta = Path(pasta_saida)
    pasta_tmp = pasta / "entradas"
    pasta_tmp.mkdir(parents=True, exist_ok=True)
    gpkg = _gpkg_mais_recente()

    tarefas = [(float(m), float(r), float(vazao_t_h), gpkg, str(pasta_tmp)) for r in retornos for m in multiplos]
    print(f"=== C3 — EXPANSÃO ({len(tarefas)} cenários: mult={list(multiplos)}, ret={list(retornos)}, "
          f"vazão={int(vazao_t_h)} t/h) ===", flush=True)
    escolhidos: dict[tuple[float, float], dict] = {}
    historicos: list[dict] = []
    if paralelo:
        with ProcessPoolExecutor(max_workers=max(1, min(len(tarefas), os.cpu_count() or 2))) as ex:
            futs = [ex.submit(_worker_cenario, t) for t in tarefas]
            for f in as_completed(futs):
                ch, esc, hist = f.result()
                escolhidos[ch] = esc
                historicos.extend(hist)
    else:
        for t in tarefas:
            ch, esc, hist = _worker_cenario(t)
            escolhidos[ch] = esc
            historicos.extend(hist)

    dfs = consolidar_c3(escolhidos, historicos, vazao_t_h)
    arq_xlsx = pasta / "expansao_c3_2025.xlsx"
    with pd.ExcelWriter(arq_xlsx, engine="openpyxl") as w:
        for aba, df in dfs.items():
            df.to_excel(w, sheet_name=aba[:31], index=False)
    (pasta / "csv").mkdir(exist_ok=True)
    for aba, df in dfs.items():
        df.to_csv(pasta / "csv" / f"c3_{aba}.csv", index=False, encoding="utf-8-sig")
    grafs = gerar_graficos_c3(dfs, pasta)
    print(f"\nExcel: {arq_xlsx}")
    for g in grafs:
        print(f"Gráfico: {g}")
    print("\nLimiar 70%:\n" + dfs["limiar_70pct"].to_string(index=False))
    return {"dfs": dfs, "xlsx": str(arq_xlsx), "graficos": grafs}


if __name__ == "__main__":
    _arg = lambda k, d: next((a.split("=", 1)[1] for a in sys.argv if a.startswith(f"--{k}=")), d)
    ms = tuple(float(x) for x in str(_arg("multiplos", ",".join(map(str, MULTIPLOS_PADRAO)))).split(","))
    rs = tuple(float(x) for x in str(_arg("retornos", ",".join(map(str, RETORNOS_PADRAO)))).split(","))
    rodar(multiplos=ms, retornos=rs, vazao_t_h=float(_arg("vazao", VAZAO_PADRAO_TH)),
          paralelo="--sequencial" not in sys.argv, pasta_saida=_arg("pasta-saida", "saidas/etapa_4_c3"))
