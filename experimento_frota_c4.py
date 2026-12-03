"""Etapa 3 (C4) — Frota mínima e sensibilidade ao tamanho da frota.

Varre a frota de 10 a 20 comboios 2x2 (composição proporcional à frota real de 2025: 17 comboios em pool
compartilhado de LDC / TNPM_PBV / EGTM), sob o Cenário Base 2025 (`diario`, `partida_escalonada = nao`,
`aquecimento = 0`), 10 replicações com Números Aleatórios Comuns (CRN), em 3 regimes:
  - `sem`     : SEM coordenação de troca de chatas;
  - `empresa` : COM coordenação, `escopo_coordenacao = empresa`;
  - `global`  : COM coordenação, `escopo_coordenacao = global`.

A demanda 2025 é de pool compartilhado (`empresa = None`): não há rateio por empresa a recalcular; o volume
total (2,04 Mt) é fixo e só a capacidade da frota varia.

Critério operacional de ausência de backlog (definição deste experimento):
  prazo_s = 334 dias (01/fev → 31/dez) + ciclo médio da frota (a última carga liberada em 31/dez ainda precisa
  completar a viagem). `folga_dias = prazo - horizonte_concluido`; sem backlog quando `folga_dias >= 0`
  (média das replicações e, no critério conservador, em TODAS as replicações).

Uso:
    python experimento_frota_c4.py
    python experimento_frota_c4.py --replicacoes=10 --pasta-saida=saidas/etapa_3_c4 --frotas=10,12,17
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
from openpyxl import load_workbook

from exemplo_demanda_2025 import _gpkg_mais_recente, gerar_planilha_cenario_2025
from htp import carregar_entrada, carregar_grafo, rodar_replicacoes
from htp.estocastico import aplicar_holm_bonferroni, resumo_estatistico, t_pareado_pvalor as _t_pareado_pvalor

DIAS_ANO_OPERACAO = 334.0                      # 01/fev → 31/dez
FROTAS_PADRAO = tuple(range(10, 21))
REGIMES = (("sem", False, "empresa"), ("empresa", True, "empresa"), ("global", True, "global"))

# Tipos de comboio da frota real 2025 (prefixo, empresa, qtd_real, empurrador, coluna_1, coluna_2)
TIPOS_FROTA = (
    ("LDC_A", "LDC", 4, "EMP_PADRAO", "CHATA_1500;CHATA_1500", "CHATA_1500;CHATA_1500"),
    ("LDC_B", "LDC", 2, "EMP_PADRAO", "CHATA_1170;CHATA_1170", "CHATA_1170;CHATA_1170"),
    ("TNPM", "TNPM_PBV", 5, "EMP_PADRAO", "CHATA_1500;CHATA_1500", "CHATA_1500;CHATA_1500"),
    ("TNPM_M", "TNPM_PBV", 1, "EMP_PADRAO", "CHATA_1500;CHATA_1628", "CHATA_1628;CHATA_1628"),
    ("PBV", "TNPM_PBV", 2, "EMP_PADRAO", "CHATA_1560;CHATA_1560", "CHATA_1560;CHATA_1560"),
    ("EGTM", "EGTM", 3, "EMP_PADRAO", "CHATA_1628;CHATA_1628", "CHATA_1628;CHATA_1628"),
)


def alocar_frota(n: int) -> list[int]:
    """Distribui `n` comboios entre os 6 tipos da frota real por maior resto (n = 17 reproduz a frota real)."""
    base = [t[2] for t in TIPOS_FROTA]
    total = sum(base)
    exatos = [b * n / total for b in base]
    qtd = [int(x) for x in exatos]
    faltam = n - sum(qtd)
    ordem = sorted(range(len(base)), key=lambda i: (exatos[i] - qtd[i], base[i]), reverse=True)
    for i in ordem[:faltam]:
        qtd[i] += 1
    return qtd


def gerar_planilha_frota(caminho_xlsx: str, grafo, n_comboios: int) -> list[int]:
    """Gera a planilha do cenário base 2025 e reescreve a aba Comboios com `n_comboios` comboios."""
    gerar_planilha_cenario_2025(caminho_xlsx, grafo, meses=None)
    qtd = alocar_frota(n_comboios)
    wb = load_workbook(caminho_xlsx)
    ws = wb["Comboios"]
    ws.delete_rows(2, ws.max_row)
    for (prefixo, emp, _, empurrador, c1, c2), q in zip(TIPOS_FROTA, qtd):
        if q > 0:
            ws.append([prefixo, emp, q, empurrador, c1, c2, None, None])
    wb.save(caminho_xlsx)
    return qtd


def _worker(tarefa: tuple) -> tuple[int, str, dict, float]:
    n, regime, coord, escopo, xlsx, gpkg, n_rep, sem_ini, est = tarefa
    t0 = time.time()
    grafo = carregar_grafo(gpkg)
    ent = carregar_entrada(xlsx, grafo)
    ent.parametros.escopo_coordenacao = escopo
    res = rodar_replicacoes(grafo, ent, n_replicacoes=n_rep, semente_inicial=sem_ini,
                            coordenacao=coord, estocastico=est, aquecimento_extra_s=None)
    return n, regime, res, time.time() - t0


def _mapa(lista: list[dict], chave: str) -> dict[str, dict]:
    return {str(r[chave]): r for r in lista}


def _por_rep(r: dict, n: int) -> list[dict]:
    """Métricas derivadas por replicação."""
    out = []
    for m in r["replicacoes"]:
        prazo_d = DIAS_ANO_OPERACAO + m["tempo_ciclo_medio_h"] / 24.0
        util_frota = (m["n_viagens"] * m["tempo_ciclo_medio_h"]) / (n * m["tempo_total_h"]) if m["tempo_total_h"] > 0 else 0.0
        out.append({**m, "prazo_dias": prazo_d, "folga_dias": prazo_d - m["tempo_total_dias"],
                    "ciclo_x_frota_h": m["tempo_ciclo_medio_h"] * n, "utilizacao_frota": util_frota})
    return out


def consolidar(resultados: dict[tuple[int, str], dict], tempos: dict[tuple[int, str], float]) -> dict[str, pd.DataFrame]:
    linhas, linhas_rep = [], []
    reps: dict[tuple[int, str], list[dict]] = {}
    for (n, regime), r in sorted(resultados.items()):
        pr = _por_rep(r, n)
        reps[(n, regime)] = pr
        agg = lambda k: resumo_estatistico([x[k] for x in pr])
        ests = _mapa(r["secoes_mc"]["estruturas"], "estrutura_id")
        terms = _mapa(r["secoes_mc"]["terminais"], "estrutura_id")
        folgas = [x["folga_dias"] for x in pr]
        row = {"n_comboios": n, "regime": regime,
               "composicao": "/".join(map(str, alocar_frota(n)))}
        for k, nome in (("tempo_total_dias", "horizonte_dias"), ("folga_dias", "folga_dias"),
                        ("tempo_ciclo_medio_h", "ciclo_medio_h"), ("ciclo_x_frota_h", "ciclo_x_frota_h"),
                        ("utilizacao_frota", "utilizacao_frota"), ("fila_terminais_h", "fila_terminais_h"),
                        ("fila_eclusas_h", "fila_eclusas_h"), ("fila_total_h", "fila_total_h"),
                        ("total_eclusagens", "eclusagens"), ("n_pareamentos", "pareamentos"),
                        ("espera_parceiro_total_h", "espera_parceiro_h"), ("pct_entregue", "pct_entregue")):
            s = agg(k)
            row[f"{nome}"] = s["media"]
            row[f"{nome}_ic95"] = s["ic95_meia_largura"]
        row["folga_min_dias"] = min(folgas)
        row["sem_backlog_media"] = row["folga_dias"] >= 0
        row["sem_backlog_todas_rep"] = min(folgas) >= 0
        for eid, ap in (("EST74", "berco_sao_simao"), ("EST17", "berco_pederneiras")):
            row[f"util_{ap}"] = terms.get(eid, {}).get("utilizacao_bercos_media", 0.0)
        for eid, ap in (("EST36", "nova_avanhandava"), ("EST33", "promissao"), ("EST22", "bariri"), ("EST28", "ibitinga")):
            row[f"util_{ap}"] = ests.get(eid, {}).get("utilizacao_media", 0.0)
        row["util_eclusa_max"] = max(row[f"util_{a}"] for a in ("nova_avanhandava", "promissao", "bariri", "ibitinga"))
        row["tempo_s"] = tempos.get((n, regime), 0.0)
        linhas.append(row)
        for x in pr:
            linhas_rep.append({"n_comboios": n, "regime": regime, **x})
    df = pd.DataFrame(linhas)

    # --- frota mínima por regime
    mins = []
    for regime in [r[0] for r in REGIMES]:
        d = df[df["regime"] == regime].sort_values("n_comboios")
        ok_m = d[d["sem_backlog_media"]]
        ok_t = d[d["sem_backlog_todas_rep"]]
        mins.append({"regime": regime,
                     "frota_minima_media": int(ok_m["n_comboios"].min()) if len(ok_m) else None,
                     "frota_minima_todas_rep": int(ok_t["n_comboios"].min()) if len(ok_t) else None,
                     "criterio": "folga_dias >= 0 (prazo = 334 d + ciclo médio)"})
    df_min = pd.DataFrame(mins)

    # --- testes pareados (CRN): global vs empresa; empresa vs sem; global vs sem
    comp = []
    pares = (("global", "empresa"), ("empresa", "sem"), ("global", "sem"))
    metricas = (("tempo_ciclo_medio_h", "Ciclo médio (h)"), ("tempo_total_dias", "Horizonte (dias)"),
                ("fila_total_h", "Fila total (h)"), ("total_eclusagens", "Eclusagens"))
    for a, b in pares:
        for mk, ml in metricas:
            linhas_m, pvs = [], []
            for n in sorted({k[0] for k in reps}):
                if (n, a) not in reps or (n, b) not in reps:
                    continue
                va = [x[mk] for x in reps[(n, a)]]
                vb = [x[mk] for x in reps[(n, b)]]
                difs = [x - y for x, y in zip(va, vb)]
                s = resumo_estatistico(difs)
                t, p = _t_pareado_pvalor(difs)
                mb = sum(vb) / len(vb)
                pvs.append(p)
                linhas_m.append({"comparacao": f"{a} − {b}", "n_comboios": n, "metrica": mk, "descricao": ml,
                                 "media_a": sum(va) / len(va), "media_b": mb, "delta": s["media"],
                                 "ic95_meia_largura": s["ic95_meia_largura"],
                                 "efeito_relativo_pct": (s["media"] / mb) if abs(mb) > 1e-12 else 0.0,
                                 "t_pareado": t, "p_valor": p})
            for lm, pa in zip(linhas_m, aplicar_holm_bonferroni(pvs)):
                lm["p_valor_holm"] = pa
                comp.append(lm)
    return {"resumo": df, "frota_minima": df_min, "pareado_crn": pd.DataFrame(comp),
            "replicacoes_brutas": pd.DataFrame(linhas_rep)}


def gerar_graficos(dfs: dict[str, pd.DataFrame], pasta: Path) -> list[str]:
    df = dfs["resumo"]
    cores = {"sem": "#7f7f7f", "empresa": "#1f77b4", "global": "#d62728"}
    rot = {"sem": "SEM coordenação", "empresa": "COM (escopo empresa)", "global": "COM (escopo global)"}
    fig, ax = plt.subplots(2, 3, figsize=(18, 9.5))
    def linha(a, col, ic, titulo, ylab, ref=None):
        for rg in cores:
            d = df[df["regime"] == rg].sort_values("n_comboios")
            a.errorbar(d["n_comboios"], d[col], yerr=d[ic] if ic else None, color=cores[rg], marker="o", capsize=3,
                       lw=1.6, label=rot[rg])
        if ref is not None:
            a.axhline(ref, color="black", ls=":", lw=1)
        a.axvline(17, color="green", ls="--", lw=1, alpha=0.6)
        a.set_title(titulo); a.set_xlabel("nº de comboios"); a.set_ylabel(ylab); a.grid(alpha=0.3)
    linha(ax[0][0], "folga_dias", "folga_dias_ic95", "(a) Folga frente ao prazo (≥ 0 = sem backlog)", "dias", 0)
    linha(ax[0][1], "ciclo_medio_h", "ciclo_medio_h_ic95", "(b) Ciclo médio", "h")
    linha(ax[0][2], "ciclo_x_frota_h", "ciclo_x_frota_h_ic95", "(c) Ciclo médio × frota", "comboio·h")
    linha(ax[1][0], "utilizacao_frota", "utilizacao_frota_ic95", "(d) Utilização da frota", "fração do tempo")
    linha(ax[1][1], "fila_total_h", "fila_total_h_ic95", "(e) Fila total (terminais + estruturas)", "h/ano")
    d = df[df["regime"] == "global"].sort_values("n_comboios")
    ax[1][2].plot(d["n_comboios"], d["util_berco_sao_simao"] * 100, "o-", label="berço São Simão (EST74)")
    ax[1][2].plot(d["n_comboios"], d["util_nova_avanhandava"] * 100, "s-", label="Nova Avanhandava (EST36)")
    ax[1][2].plot(d["n_comboios"], d["util_eclusa_max"] * 100, "^--", label="eclusa mais carregada")
    ax[1][2].axvline(17, color="green", ls="--", lw=1, alpha=0.6)
    ax[1][2].set_title("(f) Utilização de berço e eclusas (escopo global)"); ax[1][2].set_xlabel("nº de comboios")
    ax[1][2].set_ylabel("%"); ax[1][2].grid(alpha=0.3); ax[1][2].legend(fontsize=8)
    ax[0][0].legend(fontsize=8)
    fig.suptitle("C4 — Frota mínima e sensibilidade à frota (despacho diário, 10 rep. CRN)")
    fig.tight_layout()
    arq = pasta / "c4_frota.png"
    fig.savefig(arq, dpi=150)
    plt.close(fig)
    return [str(arq)]


def rodar(n_rep: int = 10, frotas: tuple[int, ...] = FROTAS_PADRAO, semente_inicial: int = 1,
          estocastico: bool = True, paralelo: bool = True, pasta_saida: str = "saidas/etapa_3_c4") -> dict:
    pasta = Path(pasta_saida)
    (pasta / "entradas").mkdir(parents=True, exist_ok=True)
    gpkg = _gpkg_mais_recente()
    g0 = carregar_grafo(gpkg)
    tarefas = []
    for n in frotas:
        xlsx = str(pasta / "entradas" / f"frota_{n:02d}.xlsx")
        gerar_planilha_frota(xlsx, g0, n)
        for regime, coord, escopo in REGIMES:
            tarefas.append((n, regime, coord, escopo, xlsx, gpkg, n_rep, semente_inicial, estocastico))
    print(f"=== C4 — {len(frotas)} frotas x 3 regimes x {n_rep} rep. CRN = {len(tarefas) * n_rep} simulações ===", flush=True)
    resultados, tempos = {}, {}
    if paralelo:
        with ProcessPoolExecutor(max_workers=max(1, min(len(tarefas), (os.cpu_count() or 2)))) as ex:
            futs = [ex.submit(_worker, t) for t in tarefas]
            for k, f in enumerate(as_completed(futs), start=1):
                n, rg, res, dur = f.result()
                resultados[(n, rg)] = res
                tempos[(n, rg)] = dur
                st = res["estatisticas"]
                print(f"  [{k}/{len(tarefas)}] N={n:2d} {rg:<8} {dur:5.0f}s | horizonte={st['tempo_total_dias']['media']:.1f} d | "
                      f"ciclo={st['tempo_ciclo_medio_h']['media']:.1f} h", flush=True)
    else:
        for k, t in enumerate(tarefas, start=1):
            n, rg, res, dur = _worker(t)
            resultados[(n, rg)] = res
            tempos[(n, rg)] = dur
            print(f"  [{k}/{len(tarefas)}] N={n} {rg} {dur:.0f}s", flush=True)

    dfs = consolidar(resultados, tempos)
    arq_xlsx = pasta / "frota_c4_2025.xlsx"
    with pd.ExcelWriter(arq_xlsx, engine="openpyxl") as w:
        for aba, df in dfs.items():
            df.to_excel(w, sheet_name=aba[:31], index=False)
    (pasta / "csv").mkdir(exist_ok=True)
    for aba, df in dfs.items():
        df.to_csv(pasta / "csv" / f"c4_{aba}.csv", index=False, encoding="utf-8-sig")
    graf = gerar_graficos(dfs, pasta)
    print(f"\nExcel: {arq_xlsx}\nGráfico: {graf[0]}")
    print("\nFrota mínima:\n" + dfs["frota_minima"].to_string(index=False))
    return {"dfs": dfs, "xlsx": str(arq_xlsx), "graficos": graf}


if __name__ == "__main__":
    _arg = lambda k, d: next((a.split("=", 1)[1] for a in sys.argv if a.startswith(f"--{k}=")), d)
    _est = "--deterministico" not in sys.argv
    rodar(n_rep=int(_arg("replicacoes", 10 if _est else 1)), semente_inicial=int(_arg("semente", 1)),
          frotas=tuple(int(x) for x in str(_arg("frotas", ",".join(map(str, FROTAS_PADRAO)))).split(",")),
          estocastico=_est, paralelo="--sequencial" not in sys.argv,
          pasta_saida=_arg("pasta-saida", "saidas/etapa_3_c4"))
