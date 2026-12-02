"""Etapa 3 (C1) — Experimento de Liberação Diluída da Demanda (`modo_despacho`).

Compara os 4 regimes de chegada/liberação da demanda de 2025 (2,04 Mt, fev–dez, 17 comboios) sob
Números Aleatórios Comuns (CRN, 10 replicações pareadas SEM e COM coordenação):
  1. `mensal_lote`: volume mensal liberado integralmente às 00:00 do dia 1º (padrão base);
  2. `semanal`: 4 parcelas semanais acumuladas no estoque do terminal;
  3. `diario`: parcelas diárias acumuladas no estoque, liberando viagem cheia ao atingir a capacidade
     do comboio e fechando o resíduo no último dia do mês;
  4. `estocastico_poisson`: chegadas de lotes (6.000 t) via processo de Poisson na taxa média mensal.

Uso:
    python experimento_despacho_c1.py
    python experimento_despacho_c1.py --replicacoes=10 --pasta-saida=saidas/etapa_3_c1
    python experimento_despacho_c1.py --sequencial
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, as_completed
import math
import os
from pathlib import Path
import sys
import time

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

from exemplo_demanda_2025 import _gpkg_mais_recente, gerar_planilha_cenario_2025
from htp import carregar_entrada, carregar_grafo, comparar_ab_replicacoes
from htp.estocastico import resumo_estatistico
from htp.parametros import OPCOES_MODO_DESPACHO

ROTULOS_MODO = {
    "mensal_lote": "Mensal em lote",
    "semanal": "Semanal",
    "diario": "Diário",
    "estocastico_poisson": "Poisson",
}


# ------------------------------------------------------------------------------------------ estatística pareada + Holm-Bonferroni
def _t_pareado_pvalor(difs: list[float]) -> tuple[float, float]:
    """Estatística t pareada bilateral e p-valor exato (via distribuição t de Student em scipy ou aproximação precisa)."""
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
        # Aproximação normal com correção de Cornfield-Tukey para gl = n - 1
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


# ------------------------------------------------------------------------------------------ worker paralelo
def _executar_modo_worker(tarefa: tuple) -> tuple[str, dict, float]:
    modo, gpkg, xlsx_cenario, n_rep, semente_ini, estocastico, progresso_interno = tarefa
    t0 = time.time()
    grafo = carregar_grafo(gpkg)
    ent = carregar_entrada(xlsx_cenario, grafo)
    ent.parametros.modo_despacho = modo
    ab = comparar_ab_replicacoes(
        grafo,
        ent,
        n_replicacoes=n_rep,
        semente_inicial=semente_ini,
        estocastico=estocastico,
        aquecimento_extra_s=None,
        progresso=progresso_interno,
    )
    return modo, ab, time.time() - t0


def _mapa(lista: list[dict], chave: str) -> dict[str, dict]:
    return {str(r[chave]): r for r in lista}


# ------------------------------------------------------------------------------------------ consolidação
def consolidar_c1(resultados: dict[str, dict], tempos_exec_s: dict[str, float]) -> dict[str, pd.DataFrame]:
    linhas_resumo: list[dict] = []
    linhas_mecl: list[dict] = []
    linhas_mterm: list[dict] = []
    linhas_reps: list[dict] = []

    for modo in OPCOES_MODO_DESPACHO:
        if modo not in resultados:
            continue
        ab = resultados[modo]
        for coord_lbl, chave_c in (("COM", "com_coordenacao"), ("SEM", "sem_coordenacao")):
            bloco = ab[chave_c]
            st = bloco["estatisticas"]
            sec = bloco["secoes_mc"]
            terms = _mapa(sec["terminais"], "estrutura_id")
            ests = _mapa(sec["estruturas"], "estrutura_id")
            mecl = _mapa(sec.get("mensal_eclusas", []), "chave")
            mterm = _mapa(sec.get("mensal_terminais", []), "chave")

            ss = terms.get("EST74", {})
            pe = terms.get("EST17", {})
            ss_ago = next((v for k, v in mterm.items() if k.startswith("EST74_") and k.endswith("_M08")), {})
            pe_ago = next((v for k, v in mterm.items() if k.startswith("EST17_") and k.endswith("_M08")), {})

            row = {
                "modo_despacho": modo,
                "modo_rotulo": ROTULOS_MODO.get(modo, modo),
                "coordenacao": coord_lbl,
                "horizonte_dias_media": st["tempo_total_dias"]["media"],
                "horizonte_dias_ic95": st["tempo_total_dias"]["ic95_meia_largura"],
                "volume_entregue_t": st["volume_entregue_t"]["media"],
                "viagens_cheias_media": st["viagens_cheias"]["media"],
                "viagens_parciais_media": st["viagens_parciais"]["media"],
                "ciclo_medio_h": st["tempo_ciclo_medio_h"]["media"],
                "ciclo_medio_ic95": st["tempo_ciclo_medio_h"]["ic95_meia_largura"],
                "vel_comercial_efetiva_kmh": st["vel_comercial_efetiva_media_kmh"]["media"],
                "vel_comercial_ciclo_livre_kmh": st["vel_comercial_ciclo_livre_media_kmh"]["media"],
                "fila_media_sao_simao_h": ss.get("espera_fila_media_h_media", 0.0),
                "fila_media_sao_simao_ic95": ss.get("espera_fila_media_h_ic95", 0.0),
                "fila_media_pederneiras_h": pe.get("espera_fila_media_h_media", 0.0),
                "fila_media_pederneiras_ic95": pe.get("espera_fila_media_h_ic95", 0.0),
                "fila_total_terminais_h": st["fila_terminais_h"]["media"],
                "fila_total_terminais_ic95": st["fila_terminais_h"]["ic95_meia_largura"],
                "pct_ciclo_fila_terminais": st["pct_ciclo_fila_terminais"]["media"],
                "pct_ciclo_fila_terminais_ic95": st["pct_ciclo_fila_terminais"]["ic95_meia_largura"],
                "pct_fila_total_nos_terminais": st["pct_fila_total_nos_terminais"]["media"],
                "util_berco_sao_simao_anual": ss.get("utilizacao_bercos_media", 0.0),
                "util_berco_sao_simao_ago": ss_ago.get("utilizacao_berco_media", 0.0),
                "util_berco_pederneiras_anual": pe.get("utilizacao_bercos_media", 0.0),
                "util_berco_pederneiras_ago": pe_ago.get("utilizacao_berco_media", 0.0),
                "fila_total_eclusas_h": st["fila_eclusas_h"]["media"],
                "fila_total_eclusas_ic95": st["fila_eclusas_h"]["ic95_meia_largura"],
                "n_pareamentos_media": st["n_pareamentos"]["media"],
                "passagens_economizadas_media": st["passagens_economizadas"]["media"],
                "espera_parceiro_h_media": st["espera_parceiro_total_h"]["media"],
            }
            for eid, apelido in (("EST36", "nova_avanhandava"), ("EST33", "promissao"),
                                 ("EST22", "bariri"), ("EST28", "ibitinga")):
                ed = ests.get(eid, {})
                m8 = mecl.get(f"{eid}_M08", {})
                row[f"util_anual_{apelido}"] = ed.get("utilizacao_media", 0.0)
                row[f"util_so_camara_{apelido}"] = ed.get("utilizacao_so_camara_media", 0.0)
                row[f"util_ago_{apelido}"] = m8.get("utilizacao_media", 0.0)
            linhas_resumo.append(row)

            for r in sec.get("mensal_eclusas", []):
                linhas_mecl.append({"modo_despacho": modo, "coordenacao": coord_lbl, **r})
            for r in sec.get("mensal_terminais", []):
                linhas_mterm.append({"modo_despacho": modo, "coordenacao": coord_lbl, **r})
            for rep in bloco["replicacoes"]:
                linhas_reps.append({"modo_despacho": modo, "coordenacao": coord_lbl, **rep})

    # Comparações pareadas CRN: (1) cada modo diluído vs `mensal_lote` (COM coordenação)
    linhas_vs_lote: list[dict] = []
    if "mensal_lote" in resultados:
        base_reps = resultados["mensal_lote"]["com_coordenacao"]["replicacoes"]
        metricas_comp = (
            ("tempo_ciclo_medio_h", "Ciclo médio (h)"),
            ("fila_terminais_h", "Fila total nos terminais (h)"),
            ("pct_ciclo_fila_terminais", "% do ciclo em fila de terminal"),
            ("fila_eclusas_h", "Fila total nas eclusas (h)"),
        )
        for met_k, met_lbl in metricas_comp:
            pvals_fam: list[float] = []
            temp_rows: list[dict] = []
            v_base = [float(r[met_k]) for r in base_reps]
            media_base = sum(v_base) / len(v_base)
            for modo in ("semanal", "diario", "estocastico_poisson"):
                if modo not in resultados:
                    continue
                mod_reps = resultados[modo]["com_coordenacao"]["replicacoes"]
                v_mod = [float(r[met_k]) for r in mod_reps]
                difs = [b - m for b, m in zip(v_base, v_mod)]   # redução frente ao lote mensal
                st_d = resumo_estatistico(difs)
                t_st, pv = _t_pareado_pvalor(difs)
                pvals_fam.append(pv)
                temp_rows.append({
                    "metrica": met_k,
                    "descricao": met_lbl,
                    "modo_comparado": modo,
                    "media_mensal_lote": media_base,
                    "media_modo_diluido": sum(v_mod) / len(v_mod),
                    "reducao_media_crn": st_d["media"],
                    "ic95_meia_largura": st_d["ic95_meia_largura"],
                    "efeito_relativo_pct": (-st_d["media"] / media_base) if abs(media_base) > 1e-12 else 0.0,
                    "t_pareado": t_st,
                    "p_valor": pv,
                })
            adjs = aplicar_holm_bonferroni(pvals_fam)
            for tr, pa in zip(temp_rows, adjs):
                tr["p_valor_holm"] = pa
                linhas_vs_lote.append(tr)

    # Comparação pareada CRN: (2) ganho da coordenação (SEM - COM) dentro de cada modo
    linhas_coord: list[dict] = []
    for met_k, met_lbl, k_sem in (
        ("eclusagens_economizadas", "Eclusagens economizadas", "total_eclusagens"),
        ("fila_estruturas_economizada_h", "Fila em estruturas economizada (h)", "fila_estruturas_h"),
        ("tempo_ciclo_economizado_h", "Redução do ciclo médio (h)", "tempo_ciclo_medio_h"),
    ):
        pvals_fam = []
        temp_rows = []
        for modo in OPCOES_MODO_DESPACHO:
            if modo not in resultados:
                continue
            ab = resultados[modo]
            difs = [float(p[met_k]) for p in ab["diferencas_pareadas"]]
            base_sem = [float(r[k_sem]) for r in ab["sem_coordenacao"]["replicacoes"]]
            m_sem = sum(base_sem) / len(base_sem)
            st_d = resumo_estatistico(difs)
            t_st, pv = _t_pareado_pvalor(difs)
            pvals_fam.append(pv)
            temp_rows.append({
                "metrica": met_k,
                "descricao": met_lbl,
                "modo_despacho": modo,
                "media_sem_coord": m_sem,
                "ganho_pareado_sem_menos_com": st_d["media"],
                "ic95_meia_largura": st_d["ic95_meia_largura"],
                "efeito_relativo_pct": (-st_d["media"] / m_sem) if abs(m_sem) > 1e-12 else 0.0,
                "t_pareado": t_st,
                "p_valor": pv,
            })
        for tr, pa in zip(temp_rows, aplicar_holm_bonferroni(pvals_fam)):
            tr["p_valor_holm"] = pa
            linhas_coord.append(tr)

    meta_base = dict(next(iter(resultados.values()))["metadados"])
    meta_rows = [{"parametro": k, "valor": str(v)} for k, v in meta_base.items()]
    for m, ts in tempos_exec_s.items():
        meta_rows.append({"parametro": f"tempo_execucao_{m}_s", "valor": f"{ts:.2f}"})

    return {
        "resumo_modos": pd.DataFrame(linhas_resumo),
        "crn_vs_mensal_lote": pd.DataFrame(linhas_vs_lote),
        "ganho_coordenacao_modos": pd.DataFrame(linhas_coord),
        "mensal_eclusas": pd.DataFrame(linhas_mecl),
        "mensal_terminais": pd.DataFrame(linhas_mterm),
        "replicacoes_brutas": pd.DataFrame(linhas_reps),
        "metadados": pd.DataFrame(meta_rows),
    }


# ------------------------------------------------------------------------------------------ gráficos
def gerar_graficos_c1(dfs: dict[str, pd.DataFrame], pasta: Path) -> list[str]:
    pasta.mkdir(parents=True, exist_ok=True)
    df = dfs["resumo_modos"]
    dfc = df[df["coordenacao"] == "COM"].set_index("modo_despacho").loc[list(OPCOES_MODO_DESPACHO)].reset_index()
    rotulos = [ROTULOS_MODO[m] for m in dfc["modo_despacho"]]
    x = list(range(len(rotulos)))

    # Figura 1: Filas médias nos terminais, Ciclo médio + % fila terminal, e Utilização berços (anual vs agosto)
    arq1 = pasta / "c1_filas_ciclo_utilizacao.png"
    fig, eixos = plt.subplots(1, 3, figsize=(17, 5.2))

    w = 0.36
    ax = eixos[0]
    ax.bar([i - w / 2 for i in x], dfc["fila_media_sao_simao_h"], width=w,
           yerr=dfc["fila_media_sao_simao_ic95"], capsize=4, label="São Simão (EST74)", color="#1f77b4")
    ax.bar([i + w / 2 for i in x], dfc["fila_media_pederneiras_h"], width=w,
           yerr=dfc["fila_media_pederneiras_ic95"], capsize=4, label="Pederneiras (EST17)", color="#ff7f0e")
    ax.set_xticks(x, rotulos)
    ax.set_ylabel("Fila média por operação (h)")
    ax.set_title("(a) Fila média nos terminais")
    ax.grid(axis="y", alpha=0.3)
    ax.legend(fontsize=8)

    ax2 = eixos[1]
    bars = ax2.bar(x, dfc["ciclo_medio_h"], width=0.52, yerr=dfc["ciclo_medio_ic95"], capsize=4, color="#2ca02c", alpha=0.85)
    ax2.set_xticks(x, rotulos)
    ax2.set_ylabel("Tempo de ciclo médio (h)")
    ax2.set_title("(b) Ciclo médio e % em fila de terminal")
    ax2.grid(axis="y", alpha=0.3)
    for b, pct in zip(bars, dfc["pct_ciclo_fila_terminais"]):
        ax2.text(b.get_x() + b.get_width() / 2, b.get_height() + 3, f"{pct:.1%} fila term.",
                 ha="center", va="bottom", fontsize=8.5, fontweight="bold")
    ax2.set_ylim(0, max(dfc["ciclo_medio_h"]) * 1.18)

    ax3 = eixos[2]
    ax3.bar([i - w / 2 for i in x], dfc["util_berco_sao_simao_anual"] * 100, width=w, label="São Simão (anual)", color="#4c78a8")
    ax3.bar([i + w / 2 for i in x], dfc["util_berco_sao_simao_ago"] * 100, width=w, label="São Simão (pico ago)", color="#e45756")
    ax3.plot(x, dfc["util_berco_pederneiras_ago"] * 100, "ko--", lw=1.4, label="Pederneiras (pico ago)")
    ax3.set_xticks(x, rotulos)
    ax3.set_ylim(0, 90)
    ax3.set_ylabel("Taxa de utilização do berço (%)")
    ax3.set_title("(c) Utilização dos berços (anual vs. agosto)")
    ax3.grid(axis="y", alpha=0.3)
    ax3.legend(fontsize=8)

    fig.suptitle("C1 — Impacto da liberação diluída da demanda (2025, 10 replicações CRN, COM coordenação)")
    fig.tight_layout()
    fig.savefig(arq1, dpi=160)
    plt.close(fig)

    # Figura 2: Utilização mensal (fev–dez) das 4 eclusas nos 4 modos
    arq2 = pasta / "c1_utilizacao_mensal_eclusas.png"
    me = dfs["mensal_eclusas"]
    mec = me[me["coordenacao"] == "COM"]
    fig2, axes2 = plt.subplots(2, 2, figsize=(14, 8.5), sharex=True, sharey=True)
    cores_m = {"mensal_lote": "#d62728", "semanal": "#ff7f0e", "diario": "#1f77b4", "estocastico_poisson": "#2ca02c"}
    for ax_i, (eid, titulo) in zip(
        axes2.flat,
        (("EST36", "Nova Avanhandava (EST36)"), ("EST33", "Promissão (EST33)"),
         ("EST22", "Bariri (EST22)"), ("EST28", "Ibitinga (EST28)")),
    ):
        sub_e = mec[mec["estrutura_id"] == eid]
        for modo in OPCOES_MODO_DESPACHO:
            sm = sub_e[sub_e["modo_despacho"] == modo].sort_values("mes_media")
            if not sm.empty:
                ax_i.plot(sm["mes_media"], sm["utilizacao_media"] * 100, marker="o", lw=1.8,
                          color=cores_m[modo], label=ROTULOS_MODO[modo])
        ax_i.set_title(titulo)
        ax_i.grid(alpha=0.3)
        ax_i.set_xticks(range(2, 13), ["Fev", "Mar", "Abr", "Mai", "Jun", "Jul", "Ago", "Set", "Out", "Nov", "Dez"])
    axes2[0, 0].set_ylabel("Utilização mensal (%)")
    axes2[1, 0].set_ylabel("Utilização mensal (%)")
    axes2[0, 0].legend(fontsize=8.5)
    fig2.suptitle("C1 — Utilização mensal das eclusas por modo de despacho (Fev–Dez 2025, COM coordenação)")
    fig2.tight_layout()
    fig2.savefig(arq2, dpi=160)
    plt.close(fig2)

    return [str(arq1), str(arq2)]


# ------------------------------------------------------------------------------------------ execução principal
def rodar_experimento_c1(
    n_replicacoes: int = 10,
    semente_inicial: int = 1,
    estocastico: bool = True,
    paralelo: bool = True,
    pasta_saida: str = "saidas/etapa_3_c1",
) -> dict:
    pasta = Path(pasta_saida)
    pasta.mkdir(parents=True, exist_ok=True)
    gpkg = _gpkg_mais_recente()
    xlsx_cenario = str(pasta / "entrada_c1_2025.xlsx")
    gerar_planilha_cenario_2025(xlsx_cenario, carregar_grafo(gpkg), meses=None)

    tarefas = [
        (modo, gpkg, xlsx_cenario, n_replicacoes, semente_inicial, estocastico, not paralelo)
        for modo in OPCOES_MODO_DESPACHO
    ]
    resultados: dict[str, dict] = {}
    tempos_s: dict[str, float] = {}
    print(f"=== EXPERIMENTO C1 — 4 MODOS DE DESPACHO x {n_replicacoes} REPLICAÇÕES CRN (SEM/COM) ===")
    if paralelo:
        n_workers = max(1, min(len(tarefas), os.cpu_count() or 2))
        with ProcessPoolExecutor(max_workers=n_workers) as pool:
            futs = {pool.submit(_executar_modo_worker, t): t[0] for t in tarefas}
            for fut in as_completed(futs):
                modo, ab, dur = fut.result()
                resultados[modo] = ab
                tempos_s[modo] = dur
                st_c = ab["com_coordenacao"]["estatisticas"]
                print(f"  [OK] {modo:<20} ({dur:.1f}s) | ciclo COM={st_c['tempo_ciclo_medio_h']['media']:.1f} h | "
                      f"fila term={st_c['fila_terminais_h']['media']:.1f} h "
                      f"({st_c['pct_ciclo_fila_terminais']['media']:.1%} do ciclo)", flush=True)
    else:
        for t in tarefas:
            modo, ab, dur = _executar_modo_worker(t)
            resultados[modo] = ab
            tempos_s[modo] = dur

    dfs = consolidar_c1(resultados, tempos_s)
    arq_xlsx = pasta / "despacho_c1_2025.xlsx"
    with pd.ExcelWriter(arq_xlsx, engine="openpyxl") as w:
        for aba, df in dfs.items():
            df.to_excel(w, sheet_name=aba[:31], index=False)
    pasta_csv = pasta / "csv"
    pasta_csv.mkdir(parents=True, exist_ok=True)
    for aba, df in dfs.items():
        df.to_csv(pasta_csv / f"c1_{aba}.csv", index=False, encoding="utf-8-sig")

    graficos = gerar_graficos_c1(dfs, pasta)
    print(f"\nExcel consolidado: {arq_xlsx}")
    for g in graficos:
        print(f"Gráfico gerado:    {g}")
    return {"dfs": dfs, "xlsx": str(arq_xlsx), "graficos": graficos}


if __name__ == "__main__":
    _arg = lambda k, d: next((a.split("=", 1)[1] for a in sys.argv if a.startswith(f"--{k}=")), d)
    rodar_experimento_c1(
        n_replicacoes=int(_arg("replicacoes", 10)),
        semente_inicial=int(_arg("semente", 1)),
        estocastico="--deterministico" not in sys.argv,
        paralelo="--sequencial" not in sys.argv,
        pasta_saida=_arg("pasta-saida", "saidas/etapa_3_c1"),
    )
