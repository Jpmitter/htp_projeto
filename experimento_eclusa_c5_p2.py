"""Etapa 3 (C5 Parte 2) — Pipeline em escadas duplas (b2) e sensibilidade à distância dos P.E.s.

Compara 4 cenários no Cenário Base 2025 (2,04 Mt, fev–dez, 17 comboios, COM coordenação, 10 replicações CRN):
  1. `base`: retenção monolítica (`pipeline=False`), distância P.E. nominal (`1.0x`);
  2. `pipeline_b2`: operação em pipeline em Nova Avanhandava (`EST36`, `pipeline=True`), `1.0x`;
  3. `pe_0.5x`: distância dos arcos de aproximação/P.E. das eclusas reduzida para `0.5x`;
  4. `pe_1.5x`: distância dos arcos de aproximação/P.E. das eclusas ampliada para `1.5x`.

Uso:
    python experimento_eclusa_c5_p2.py
    python experimento_eclusa_c5_p2.py --replicacoes=10 --pasta-saida=saidas/etapa_3_c5_p2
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
from experimento_despacho_c1 import _t_pareado_pvalor, aplicar_holm_bonferroni
from htp import carregar_entrada, carregar_grafo, rodar_replicacoes
from htp.estocastico import resumo_estatistico

CENARIOS = (
    ("base", "Base (1,0x, monolítica)", False, 1.0),
    ("pipeline_b2", "Pipeline b2 (EST36)", True, 1.0),
    ("pe_0.5x", "P.E. 0,5x", False, 0.5),
    ("pe_1.5x", "P.E. 1,5x", False, 1.5),
)


def _executar_cenario_worker(tarefa: tuple) -> tuple[str, dict, float]:
    chave, gpkg, xlsx, pipeline, fator_pe, n_rep, sem_ini, est, prog = tarefa
    t0 = time.time()
    grafo = carregar_grafo(gpkg)
    ent = carregar_entrada(xlsx, grafo)
    ent.parametros.eclusa_pipeline_escada_dupla = pipeline
    ent.parametros.fator_distancia_pe_eclusa = fator_pe
    res = rodar_replicacoes(
        grafo, ent, n_replicacoes=n_rep, semente_inicial=sem_ini,
        coordenacao=True, estocastico=est, aquecimento_extra_s=None, progresso=prog,
    )
    return chave, res, time.time() - t0


def _mapa(lista: list[dict], chave: str) -> dict[str, dict]:
    return {str(r[chave]): r for r in lista}


def consolidar_c5_p2(resultados: dict[str, dict], tempos_s: dict[str, float]) -> dict[str, pd.DataFrame]:
    linhas_res: list[dict] = []
    linhas_ecl: list[dict] = []

    for chave, rotulo, pipeline, fator_pe in CENARIOS:
        if chave not in resultados:
            continue
        r = resultados[chave]
        st = r["estatisticas"]
        ests = _mapa(r["secoes_mc"]["estruturas"], "estrutura_id")
        mecl = _mapa(r["secoes_mc"].get("mensal_eclusas", []), "chave")

        row = {
            "cenario": chave,
            "rotulo": rotulo,
            "pipeline_b2": pipeline,
            "fator_pe": fator_pe,
            "ciclo_medio_h": st["tempo_ciclo_medio_h"]["media"],
            "ciclo_medio_ic95": st["tempo_ciclo_medio_h"]["ic95_meia_largura"],
            "fila_eclusas_h": st["fila_eclusas_h"]["media"],
            "fila_eclusas_ic95": st["fila_eclusas_h"]["ic95_meia_largura"],
            "fila_total_h": st["fila_total_h"]["media"],
            "horizonte_dias": st["tempo_total_dias"]["media"],
        }
        for eid, apelido in (("EST36", "nova_avanhandava"), ("EST33", "promissao"),
                             ("EST22", "bariri"), ("EST28", "ibitinga")):
            ed = ests.get(eid, {})
            m8 = mecl.get(f"{eid}_M08", {})
            row[f"util_{apelido}"] = ed.get("utilizacao_media", 0.0)
            row[f"util_ic95_{apelido}"] = ed.get("utilizacao_ic95", 0.0)
            row[f"util_cam_{apelido}"] = ed.get("utilizacao_so_camara_media", 0.0)
            row[f"util_ago_{apelido}"] = m8.get("utilizacao_media", 0.0)
            row[f"fila_{apelido}_h"] = ed.get("espera_fila_total_h_media", 0.0)
            linhas_ecl.append({
                "cenario": chave, "rotulo": rotulo, "estrutura_id": eid, "nome": ed.get("nome", eid),
                "utilizacao_anual": ed.get("utilizacao_media", 0.0),
                "utilizacao_so_camara": ed.get("utilizacao_so_camara_media", 0.0),
                "utilizacao_ago": m8.get("utilizacao_media", 0.0),
                "fila_total_h": ed.get("espera_fila_total_h_media", 0.0),
                "horas_camara_h": ed.get("horas_camara_h_media", 0.0),
                "horas_desloc_pe_h": ed.get("horas_deslocamento_pe_h_media", 0.0),
            })
        linhas_res.append(row)

    linhas_crn: list[dict] = []
    if "base" in resultados:
        base_reps = resultados["base"]["replicacoes"]
        for met_k, met_lbl in (
            ("tempo_ciclo_medio_h", "Ciclo médio (h)"),
            ("fila_eclusas_h", "Fila total nas eclusas (h)"),
            ("fila_total_h", "Fila total na hidrovia (h)"),
        ):
            pvals, rows_t = [], []
            vb = [float(r[met_k]) for r in base_reps]
            mb = sum(vb) / len(vb)
            for chave, rotulo, _, _ in CENARIOS[1:]:
                if chave not in resultados:
                    continue
                vm = [float(r[met_k]) for r in resultados[chave]["replicacoes"]]
                difs = [m - b for b, m in zip(vb, vm)]   # variação frente à base
                st_d = resumo_estatistico(difs)
                t_st, pv = _t_pareado_pvalor(difs)
                pvals.append(pv)
                rows_t.append({
                    "metrica": met_k, "descricao": met_lbl, "cenario": chave, "rotulo": rotulo,
                    "media_base_diario": mb, "media_cenario": sum(vm) / len(vm),
                    "variacao_crn": st_d["media"], "ic95_meia_largura": st_d["ic95_meia_largura"],
                    "efeito_relativo_pct": (st_d["media"] / mb) if abs(mb) > 1e-12 else 0.0,
                    "t_pareado": t_st, "p_valor": pv,
                })
            for tr, pa in zip(rows_t, aplicar_holm_bonferroni(pvals)):
                tr["p_valor_holm"] = pa
                linhas_crn.append(tr)

    meta = [{"parametro": "modo_despacho_base", "valor": "diario"}]
    meta += [{"parametro": f"tempo_{k}_s", "valor": f"{v:.2f}"} for k, v in tempos_s.items()]
    return {
        "resumo_cenarios": pd.DataFrame(linhas_res),
        "crn_vs_base": pd.DataFrame(linhas_crn),
        "detalhe_eclusas": pd.DataFrame(linhas_ecl),
        "metadados": pd.DataFrame(meta),
    }


def gerar_grafico_c5_p2(df_res: pd.DataFrame, pasta: Path) -> str:
    arq = pasta / "c5_p2_eclusas_pe_pipeline.png"
    rotulos = list(df_res["rotulo"])
    x = list(range(len(rotulos)))
    w = 0.28

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14, 5.2))
    ax1.bar([i - w for i in x], df_res["util_nova_avanhandava"] * 100, width=w,
            yerr=df_res["util_ic95_nova_avanhandava"] * 100, capsize=3, label="Nova Avanhandava (EST36)", color="#d62728")
    ax1.bar(x, df_res["util_promissao"] * 100, width=w,
            yerr=df_res["util_ic95_promissao"] * 100, capsize=3, label="Promissão (EST33)", color="#ff7f0e")
    ax1.bar([i + w for i in x], df_res["util_bariri"] * 100, width=w,
            yerr=df_res["util_ic95_bariri"] * 100, capsize=3, label="Bariri (EST22)", color="#1f77b4")
    ax1.set_xticks(x, rotulos, rotation=12)
    ax1.set_ylabel("Utilização anual da eclusa (%)")
    ax1.set_title("(a) Utilização anual das eclusas")
    ax1.grid(axis="y", alpha=0.3)
    ax1.legend(fontsize=8)

    ax2.bar(x, df_res["fila_eclusas_h"], width=0.48, yerr=df_res["fila_eclusas_ic95"], capsize=4, color="#2ca02c")
    ax2.set_xticks(x, rotulos, rotation=12)
    ax2.set_ylabel("Fila total acumulada nas eclusas (h/ano)")
    ax2.set_title("(b) Fila acumulada nas eclusas")
    ax2.grid(axis="y", alpha=0.3)

    fig.suptitle("C5 (Parte 2) — Pipeline b2 e distância dos P.E.s sob despacho diário (10 rep. CRN)")
    fig.tight_layout()
    fig.savefig(arq, dpi=160)
    plt.close(fig)
    return str(arq)


def rodar_experimento_c5_p2(n_replicacoes: int = 10, semente_inicial: int = 1, estocastico: bool = True,
                            paralelo: bool = True, pasta_saida: str = "saidas/etapa_3_c5_p2") -> dict:
    pasta = Path(pasta_saida)
    pasta.mkdir(parents=True, exist_ok=True)
    gpkg = _gpkg_mais_recente()
    xlsx = str(pasta / "entrada_c5_p2_2025.xlsx")
    gerar_planilha_cenario_2025(xlsx, carregar_grafo(gpkg), meses=None)

    tarefas = [
        (ch, gpkg, xlsx, pip, fpe, n_replicacoes, semente_inicial, estocastico, not paralelo)
        for ch, _, pip, fpe in CENARIOS
    ]
    resultados: dict[str, dict] = {}
    tempos_s: dict[str, float] = {}
    print(f"=== EXPERIMENTO C5-P2 — 4 CENÁRIOS x {n_replicacoes} REPLICAÇÕES CRN (COM COORD.) ===")
    if paralelo:
        with ProcessPoolExecutor(max_workers=max(1, min(len(tarefas), os.cpu_count() or 2))) as pool:
            futs = {pool.submit(_executar_cenario_worker, t): t[0] for t in tarefas}
            for fut in as_completed(futs):
                ch, res, dur = fut.result()
                resultados[ch] = res
                tempos_s[ch] = dur
                print(f"  [OK] {ch:<12} ({dur:.1f}s) | fila eclusas={res['estatisticas']['fila_eclusas_h']['media']:.1f} h", flush=True)
    else:
        for t in tarefas:
            ch, res, dur = _executar_cenario_worker(t)
            resultados[ch] = res
            tempos_s[ch] = dur

    dfs = consolidar_c5_p2(resultados, tempos_s)
    arq_xlsx = pasta / "eclusas_c5_p2_2025.xlsx"
    with pd.ExcelWriter(arq_xlsx, engine="openpyxl") as w:
        for aba, df in dfs.items():
            df.to_excel(w, sheet_name=aba[:31], index=False)
    pasta_csv = pasta / "csv"
    pasta_csv.mkdir(parents=True, exist_ok=True)
    for aba, df in dfs.items():
        df.to_csv(pasta_csv / f"c5_p2_{aba}.csv", index=False, encoding="utf-8-sig")
    graf = gerar_grafico_c5_p2(dfs["resumo_cenarios"], pasta)
    print(f"\nExcel: {arq_xlsx}\nGráfico: {graf}")
    return {"dfs": dfs, "xlsx": str(arq_xlsx), "grafico": graf}


if __name__ == "__main__":
    _arg = lambda k, d: next((a.split("=", 1)[1] for a in sys.argv if a.startswith(f"--{k}=")), d)
    rodar_experimento_c5_p2(
        n_replicacoes=int(_arg("replicacoes", 10)),
        semente_inicial=int(_arg("semente", 1)),
        estocastico="--deterministico" not in sys.argv,
        paralelo="--sequencial" not in sys.argv,
        pasta_saida=_arg("pasta-saida", "saidas/etapa_3_c5_p2"),
    )
