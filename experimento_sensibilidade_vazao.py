"""Experimento de Análise de Sensibilidade da Vazão dos Terminais (Cenário 2025 — TCC).

Avalia simetricamente 6 níveis de vazão de operação nos terminais (`400, 500, 750, 1000, 1250, 1500` t/h)
cruzados com os 2 cenários operacionais (`SEM coordenação` vs. `COM coordenação`), utilizando Números
Aleatórios Comuns (mesmas sementes Monte Carlo em todos os níveis e cenários).

Artefatos gerados para o texto do TCC:
1. Planilha consolidada: `saidas/sensibilidade_vazao_2025.xlsx`
   - `resumo_comparativo`: valores numéricos (média e IC 95%) lado a lado por vazão;
   - `tabela_tcc_formatada`: tabela pronta para colar no Word/LaTeX (`média ± IC 95%`, vírgula decimal);
   - `ganhos_coordenacao_tcc`: diferenças pareadas `SEM - COM` por vazão;
   - `terminais_por_vazao`, `eclusas_por_vazao`, `empresas_por_vazao`: detalhamento por entidade;
   - `replicacoes_brutas`: todas as rodadas individuais `(vazao_t_h, cenario, replicacao, semente)`;
   - `metadados` e `graficos_excel` (gráficos nativos editáveis no Excel).
2. Gráficos em alta resolução (300 dpi): `saidas/graficos_sensibilidade/*.png`

Uso:
    python experimento_sensibilidade_vazao.py                        # ano 2025 completo, 6 vazões, N=10 replicações
    python experimento_sensibilidade_vazao.py --replicacoes=5        # altera nº de replicações Monte Carlo
    python experimento_sensibilidade_vazao.py --fev                  # amostra rápida apenas de fevereiro/2025
    python experimento_sensibilidade_vazao.py --vazoes=400,500,1000  # subconjunto customizado de vazões
    python experimento_sensibilidade_vazao.py --sequencial           # desativa paralelismo multiprocesso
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
from openpyxl import load_workbook
from openpyxl.chart import LineChart, Reference
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
import pandas as pd

from exemplo_demanda_2025 import _gpkg_mais_recente, gerar_planilha_cenario_2025
from htp import carregar_entrada, carregar_grafo, comparar_ab_replicacoes

VAZOES_PADRAO: tuple[float, ...] = (400.0, 500.0, 750.0, 1000.0, 1250.0, 1500.0)


# ------------------------------------------------------------------------------------------ execução de cada nível (worker)
def _executar_nivel_worker(tarefa: tuple) -> tuple[float, dict, float]:
    """Executa `comparar_ab_replicacoes` (SEM e COM coordenação) para um nível simétrico de `vazao_t_h`."""
    vazao, gpkg, xlsx_cenario, n_rep, semente_ini, estocastico, aq_extra_s, progresso_interno = tarefa
    t0 = time.time()
    grafo = carregar_grafo(gpkg)
    ent = carregar_entrada(xlsx_cenario, grafo)
    for cfg in ent.terminais.values():
        cfg.vazao_t_h = float(vazao)
    # Garante que a variação estocástica incida proporcionalmente via `terminal_fator_vazao` sobre a nova vazão.
    ent.estocastico.vazao_terminais.clear()

    ab = comparar_ab_replicacoes(
        grafo,
        ent,
        n_replicacoes=n_rep,
        semente_inicial=semente_ini,
        estocastico=estocastico,
        aquecimento_extra_s=aq_extra_s,
        progresso=progresso_interno,
    )
    dur_s = time.time() - t0
    return float(vazao), ab, dur_s


# ------------------------------------------------------------------------------------------ formatação e extração p/ TCC
def _br_num(valor: float, casas: int = 2) -> str:
    s = f"{valor:,.{casas}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def _fmt_ic(media: float, ic95: float, casas: int = 2, sufixo: str = "") -> str:
    if abs(ic95) < 1e-9:
        return f"{_br_num(media, casas)}{sufixo}"
    return f"{_br_num(media, casas)} ± {_br_num(ic95, casas)}{sufixo}"


def _mapa_por_chave(lista: list[dict], chave: str) -> dict[str, dict]:
    return {str(d[chave]): d for d in lista}


def consolidar_resultados_sensibilidade(
    resultados_por_vazao: dict[float, dict],
    ano_todo: bool,
    n_replicacoes: int,
    estocastico: bool,
) -> dict[str, pd.DataFrame]:
    """Transforma `{vazao_t_h: ab_dict}` em DataFrames estruturados para análise e escrita do TCC."""
    vazoes = sorted(resultados_por_vazao)
    linhas_resumo: list[dict] = []
    linhas_tcc_fmt: list[dict] = []
    linhas_ganhos_fmt: list[dict] = []
    linhas_term: list[dict] = []
    linhas_ecl: list[dict] = []
    linhas_emp: list[dict] = []
    linhas_rep: list[dict] = []

    for v in vazoes:
        ab = resultados_por_vazao[v]
        sem, com, delta = ab["sem_coordenacao"], ab["com_coordenacao"], ab["estatisticas_delta"]
        es0, es1 = sem["estatisticas"], com["estatisticas"]

        t_sem = _mapa_por_chave(sem["secoes_mc"]["terminais"], "estrutura_id")
        t_com = _mapa_por_chave(com["secoes_mc"]["terminais"], "estrutura_id")
        e_sem = _mapa_por_chave(sem["secoes_mc"]["estruturas"], "estrutura_id")
        e_com = _mapa_por_chave(com["secoes_mc"]["estruturas"], "estrutura_id")

        ss0, ss1 = t_sem.get("EST74", {}), t_com.get("EST74", {})
        pd0, pd1 = t_sem.get("EST17", {}), t_com.get("EST17", {})
        na0, na1 = e_sem.get("EST36", {}), e_com.get("EST36", {})
        pr0, pr1 = e_sem.get("EST33", {}), e_com.get("EST33", {})
        ba0, ba1 = e_sem.get("EST22", {}), e_com.get("EST22", {})
        ib0, ib1 = e_sem.get("EST28", {}), e_com.get("EST28", {})

        # 1. Linha numérica consolidada (1 linha por vazão)
        linhas_resumo.append({
            "vazao_t_h": v,
            "tempo_berco_nominal_6000t_h": round(6000.0 / v + 58.0 / 60.0, 2),
            "horizonte_dias_sem_media": es0["tempo_total_dias"]["media"],
            "horizonte_dias_sem_ic95": es0["tempo_total_dias"]["ic95_meia_largura"],
            "horizonte_dias_com_media": es1["tempo_total_dias"]["media"],
            "horizonte_dias_com_ic95": es1["tempo_total_dias"]["ic95_meia_largura"],
            "ciclo_medio_h_sem_media": es0["tempo_ciclo_medio_h"]["media"],
            "ciclo_medio_h_sem_ic95": es0["tempo_ciclo_medio_h"]["ic95_meia_largura"],
            "ciclo_medio_h_com_media": es1["tempo_ciclo_medio_h"]["media"],
            "ciclo_medio_h_com_ic95": es1["tempo_ciclo_medio_h"]["ic95_meia_largura"],
            "util_sao_simao_pct_sem": ss0.get("utilizacao_bercos_media", 0.0) * 100.0,
            "util_sao_simao_pct_sem_ic95": ss0.get("utilizacao_bercos_ic95", 0.0) * 100.0,
            "util_sao_simao_pct_com": ss1.get("utilizacao_bercos_media", 0.0) * 100.0,
            "util_sao_simao_pct_com_ic95": ss1.get("utilizacao_bercos_ic95", 0.0) * 100.0,
            "fila_media_sao_simao_h_sem": ss0.get("espera_fila_media_h_media", 0.0),
            "fila_media_sao_simao_h_sem_ic95": ss0.get("espera_fila_media_h_ic95", 0.0),
            "fila_media_sao_simao_h_com": ss1.get("espera_fila_media_h_media", 0.0),
            "fila_media_sao_simao_h_com_ic95": ss1.get("espera_fila_media_h_ic95", 0.0),
            "fila_max_sao_simao_h_sem": ss0.get("espera_fila_max_h_media", 0.0),
            "fila_max_sao_simao_h_com": ss1.get("espera_fila_max_h_media", 0.0),
            "util_pederneiras_pct_sem": pd0.get("utilizacao_bercos_media", 0.0) * 100.0,
            "util_pederneiras_pct_com": pd1.get("utilizacao_bercos_media", 0.0) * 100.0,
            "fila_media_pederneiras_h_sem": pd0.get("espera_fila_media_h_media", 0.0),
            "fila_media_pederneiras_h_sem_ic95": pd0.get("espera_fila_media_h_ic95", 0.0),
            "fila_media_pederneiras_h_com": pd1.get("espera_fila_media_h_media", 0.0),
            "fila_media_pederneiras_h_com_ic95": pd1.get("espera_fila_media_h_ic95", 0.0),
            "util_nova_avanhandava_pct_sem": na0.get("utilizacao_media", 0.0) * 100.0,
            "util_nova_avanhandava_pct_com": na1.get("utilizacao_media", 0.0) * 100.0,
            "util_promissao_pct_sem": pr0.get("utilizacao_media", 0.0) * 100.0,
            "util_promissao_pct_com": pr1.get("utilizacao_media", 0.0) * 100.0,
            "util_bariri_pct_com": ba1.get("utilizacao_media", 0.0) * 100.0,
            "util_ibitinga_pct_com": ib1.get("utilizacao_media", 0.0) * 100.0,
            "fila_eclusas_total_h_sem": es0["fila_eclusas_h"]["media"],
            "fila_eclusas_total_h_sem_ic95": es0["fila_eclusas_h"]["ic95_meia_largura"],
            "fila_eclusas_total_h_com": es1["fila_eclusas_h"]["media"],
            "fila_eclusas_total_h_com_ic95": es1["fila_eclusas_h"]["ic95_meia_largura"],
            "fila_estruturas_total_h_sem": es0["fila_estruturas_h"]["media"],
            "fila_estruturas_total_h_com": es1["fila_estruturas_h"]["media"],
            "eclusagens_sem_media": es0["total_eclusagens"]["media"],
            "eclusagens_com_media": es1["total_eclusagens"]["media"],
            "eclusagens_economizadas_media": delta["eclusagens_economizadas"]["media"],
            "eclusagens_economizadas_ic95": delta["eclusagens_economizadas"]["ic95_meia_largura"],
            "travessias_economizadas_media": delta["travessias_economizadas"]["media"],
            "travessias_economizadas_ic95": delta["travessias_economizadas"]["ic95_meia_largura"],
            "pareamentos_com_media": delta["n_pareamentos"]["media"],
            "pareamentos_com_ic95": delta["n_pareamentos"]["ic95_meia_largura"],
            "fila_eclusas_economizada_h_media": delta["fila_eclusas_economizada_h"]["media"],
            "fila_eclusas_economizada_h_ic95": delta["fila_eclusas_economizada_h"]["ic95_meia_largura"],
            "fila_estruturas_economizada_h_media": delta["fila_estruturas_economizada_h"]["media"],
            "fila_estruturas_economizada_h_ic95": delta["fila_estruturas_economizada_h"]["ic95_meia_largura"],
            "tempo_ciclo_economizado_h_media": delta["tempo_ciclo_economizado_h"]["media"],
            "tempo_ciclo_economizado_h_ic95": delta["tempo_ciclo_economizado_h"]["ic95_meia_largura"],
            "tempo_total_economizado_h_media": delta["tempo_total_economizado_h"]["media"],
            "tempo_total_economizado_h_ic95": delta["tempo_total_economizado_h"]["ic95_meia_largura"],
        })

        # 2. Tabela formatada para colar direto no texto do TCC (SEM e COM lado a lado / linhas)
        for rot_modo, cen, ts, tp, na, pr in (
            ("Sem coordenação", es0, ss0, pd0, na0, pr0),
            ("Com coordenação", es1, ss1, pd1, na1, pr1),
        ):
            linhas_tcc_fmt.append({
                "Vazão (t/h)": int(round(v)),
                "Cenário": rot_modo,
                "Horizonte (dias)": _fmt_ic(cen["tempo_total_dias"]["media"], cen["tempo_total_dias"]["ic95_meia_largura"], 2),
                "Ciclo médio (h)": _fmt_ic(cen["tempo_ciclo_medio_h"]["media"], cen["tempo_ciclo_medio_h"]["ic95_meia_largura"], 1),
                "Ocupação São Simão (%)": _fmt_ic(ts.get("utilizacao_bercos_media", 0.0) * 100, ts.get("utilizacao_bercos_ic95", 0.0) * 100, 1),
                "Fila média São Simão (h)": _fmt_ic(ts.get("espera_fila_media_h_media", 0.0), ts.get("espera_fila_media_h_ic95", 0.0), 2),
                "Ocupação Pederneiras (%)": _fmt_ic(tp.get("utilizacao_bercos_media", 0.0) * 100, tp.get("utilizacao_bercos_ic95", 0.0) * 100, 1),
                "Fila média Pederneiras (h)": _fmt_ic(tp.get("espera_fila_media_h_media", 0.0), tp.get("espera_fila_media_h_ic95", 0.0), 2),
                "Ocupação Ecl. N. Avanhandava (%)": _fmt_ic(na.get("utilizacao_media", 0.0) * 100, na.get("utilizacao_ic95", 0.0) * 100, 1),
                "Ocupação Ecl. Promissão (%)": _fmt_ic(pr.get("utilizacao_media", 0.0) * 100, pr.get("utilizacao_ic95", 0.0) * 100, 1),
                "Fila total eclusas (h)": _fmt_ic(cen["fila_eclusas_h"]["media"], cen["fila_eclusas_h"]["ic95_meia_largura"], 1),
                "Total de eclusagens": _fmt_ic(cen["total_eclusagens"]["media"], cen["total_eclusagens"]["ic95_meia_largura"], 1),
                "Pareamentos": _fmt_ic(cen["n_pareamentos"]["media"], cen["n_pareamentos"]["ic95_meia_largura"], 1),
            })

        # 3. Tabela formatada de ganhos pareados (SEM - COM) para o TCC
        linhas_ganhos_fmt.append({
            "Vazão (t/h)": int(round(v)),
            "Pareamentos realizados": _fmt_ic(delta["n_pareamentos"]["media"], delta["n_pareamentos"]["ic95_meia_largura"], 1),
            "Eclusagens economizadas": _fmt_ic(delta["eclusagens_economizadas"]["media"], delta["eclusagens_economizadas"]["ic95_meia_largura"], 1),
            "Travessias economizadas": _fmt_ic(delta["travessias_economizadas"]["media"], delta["travessias_economizadas"]["ic95_meia_largura"], 1),
            "Fila em eclusas reduzida (h)": _fmt_ic(delta["fila_eclusas_economizada_h"]["media"], delta["fila_eclusas_economizada_h"]["ic95_meia_largura"], 1),
            "Fila em estruturas reduzida (h)": _fmt_ic(delta["fila_estruturas_economizada_h"]["media"], delta["fila_estruturas_economizada_h"]["ic95_meia_largura"], 1),
            "Redução no ciclo médio (h)": _fmt_ic(delta["tempo_ciclo_economizado_h"]["media"], delta["tempo_ciclo_economizado_h"]["ic95_meia_largura"], 2),
            "Redução no horizonte (h)": _fmt_ic(delta["tempo_total_economizado_h"]["media"], delta["tempo_total_economizado_h"]["ic95_meia_largura"], 2),
        })

        # 4. Detalhamento por entidade e replicações brutas
        for rot_modo, bloco in (("SEM", sem), ("COM", com)):
            aq_t = _mapa_por_chave((bloco.get("pos_aquecimento") or {}).get("terminais", []), "estrutura_id")
            for r in bloco["secoes_mc"]["terminais"]:
                eid = r["estrutura_id"]
                row_t = {"vazao_t_h": v, "cenario": rot_modo, **r}
                if eid in aq_t:
                    row_t["pos_aq_utilizacao_bercos_media"] = aq_t[eid].get("utilizacao_bercos_media", 0.0)
                    row_t["pos_aq_espera_fila_media_h_media"] = aq_t[eid].get("espera_fila_media_h_media", 0.0)
                linhas_term.append(row_t)
            for r in bloco["secoes_mc"]["estruturas"]:
                if r.get("tipo") == "eclusa":
                    linhas_ecl.append({"vazao_t_h": v, "cenario": rot_modo, **r})
            for r in bloco["secoes_mc"]["empresas"]:
                linhas_emp.append({"vazao_t_h": v, "cenario": rot_modo, **r})
            for r in bloco["replicacoes"]:
                linhas_rep.append({"vazao_t_h": v, "cenario": rot_modo, **r})

    meta_base = dict(resultados_por_vazao[vazoes[0]]["metadados"])
    meta_rows = [
        {"parametro": "experimento", "valor": "Análise de sensibilidade simétrica da vazão nos terminais (SEM vs COM coordenação)"},
        {"parametro": "horizonte_cenario", "valor": "Ano 2025 completo (fev–dez, 334 dias, 2.036.256 t)" if ano_todo else "Fevereiro/2025 (28 dias, 105.941 t)"},
        {"parametro": "niveis_vazao_t_h", "valor": ", ".join(str(int(round(x))) for x in vazoes)},
        {"parametro": "simetria_terminais", "valor": "Simétrica (mesma vazão nominal aplicada em São Simão EST74 e Pederneiras EST17)"},
        {"parametro": "controle_estatistico", "valor": "Números Aleatórios Comuns (mesmas sementes em todos os níveis de vazão e em SEM/COM)"},
    ] + [{"parametro": k, "valor": val} for k, val in meta_base.items()]

    return {
        "resumo_comparativo": pd.DataFrame(linhas_resumo),
        "tabela_tcc_formatada": pd.DataFrame(linhas_tcc_fmt),
        "ganhos_coordenacao_tcc": pd.DataFrame(linhas_ganhos_fmt),
        "terminais_por_vazao": pd.DataFrame(linhas_term),
        "eclusas_por_vazao": pd.DataFrame(linhas_ecl),
        "empresas_por_vazao": pd.DataFrame(linhas_emp),
        "replicacoes_brutas": pd.DataFrame(linhas_rep),
        "metadados": pd.DataFrame(meta_rows),
    }


# ------------------------------------------------------------------------------------------ exportação Excel + gráficos nativos
def exportar_sensibilidade_xlsx(dfs: dict[str, pd.DataFrame], caminho_xlsx: str) -> None:
    """Grava todas as abas formatadas e adiciona uma aba `graficos_excel` com gráficos editáveis."""
    Path(caminho_xlsx).parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(caminho_xlsx, engine="openpyxl") as writer:
        for aba, df in dfs.items():
            df.to_excel(writer, sheet_name=aba[:31], index=False)

    wb = load_workbook(caminho_xlsx)
    fill_cab = PatternFill("solid", fgColor="305496")
    fonte_cab = Font(bold=True, color="FFFFFF")
    for ws in wb.worksheets:
        ws.freeze_panes = "A2"
        for cell in ws[1]:
            cell.fill = fill_cab
            cell.font = fonte_cab
            cell.alignment = Alignment(horizontal="center", vertical="center")
        for idx, col in enumerate(ws.columns, start=1):
            larg = max(len(str(c.value or "")) for c in col[:40])
            ws.column_dimensions[get_column_letter(idx)].width = min(44, max(14, larg + 3))

    # Adiciona gráficos nativos do Excel referenciando `resumo_comparativo`
    ws_r = wb["resumo_comparativo"]
    n_lin = ws_r.max_row
    cab_r = [c.value for c in ws_r[1]]

    def _col(nome: str) -> int:
        return cab_r.index(nome) + 1

    ws_g = wb.create_sheet("graficos_excel")
    cats = Reference(ws_r, min_col=1, min_row=2, max_row=n_lin)

    # Gráfico 1: Fila média nos terminais (h) vs Vazão (t/h)
    g1 = LineChart()
    g1.title = "Fila Média nos Terminais vs. Vazão (h)"
    g1.x_axis.title = "Vazão nos terminais (t/h)"
    g1.y_axis.title = "Fila média (h)"
    g1.width, g1.height = 18, 11
    for col_nome in ("fila_media_sao_simao_h_sem", "fila_media_sao_simao_h_com",
                     "fila_media_pederneiras_h_sem", "fila_media_pederneiras_h_com"):
        g1.add_data(Reference(ws_r, min_col=_col(col_nome), min_row=1, max_row=n_lin), titles_from_data=True)
    g1.set_categories(cats)
    ws_g.add_chart(g1, "A1")

    # Gráfico 2: Deslocamento do gargalo — Ocupação (%) Terminais vs Eclusas
    g2 = LineChart()
    g2.title = "Deslocamento do Gargalo: Ocupação (%) Terminais vs. Eclusas (COM coord.)"
    g2.x_axis.title = "Vazão nos terminais (t/h)"
    g2.y_axis.title = "Taxa de ocupação (%)"
    g2.width, g2.height = 18, 11
    for col_nome in ("util_sao_simao_pct_com", "util_pederneiras_pct_com",
                     "util_nova_avanhandava_pct_com", "util_promissao_pct_com"):
        g2.add_data(Reference(ws_r, min_col=_col(col_nome), min_row=1, max_row=n_lin), titles_from_data=True)
    g2.set_categories(cats)
    ws_g.add_chart(g2, "L1")

    # Gráfico 3: Tempo médio de ciclo (h) vs Vazão
    g3 = LineChart()
    g3.title = "Tempo Médio de Ciclo (h) — SEM vs. COM Coordenação"
    g3.x_axis.title = "Vazão nos terminais (t/h)"
    g3.y_axis.title = "Ciclo médio (h)"
    g3.width, g3.height = 18, 11
    for col_nome in ("ciclo_medio_h_sem_media", "ciclo_medio_h_com_media"):
        g3.add_data(Reference(ws_r, min_col=_col(col_nome), min_row=1, max_row=n_lin), titles_from_data=True)
    g3.set_categories(cats)
    ws_g.add_chart(g3, "A24")

    wb.save(caminho_xlsx)


# ------------------------------------------------------------------------------------------ gráficos PNG 300 dpi p/ TCC
def gerar_graficos_png(df_res: pd.DataFrame, pasta_saida: str, ano_todo: bool) -> list[str]:
    """Gera 4 figuras acadêmicas (300 dpi) prontas para inserção no texto do TCC."""
    pasta = Path(pasta_saida)
    pasta.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update({
        "font.size": 10.5,
        "axes.titlesize": 11.5,
        "axes.titleweight": "bold",
        "axes.labelsize": 10.5,
        "axes.grid": True,
        "grid.alpha": 0.3,
        "grid.linestyle": "--",
        "legend.framealpha": 0.92,
    })

    x = df_res["vazao_t_h"].to_numpy()
    arquivos: list[str] = []

    # --- Figura 1: Fila média nos terminais (São Simão e Pederneiras — SEM vs COM) ---
    fig, ax = plt.subplots(figsize=(8.4, 4.8))
    ax.errorbar(x, df_res["fila_media_sao_simao_h_sem"], yerr=df_res["fila_media_sao_simao_h_sem_ic95"],
                fmt="o--", color="#C0392B", capsize=4, linewidth=1.8, label="LDC São Simão — Sem coordenação")
    ax.errorbar(x, df_res["fila_media_sao_simao_h_com"], yerr=df_res["fila_media_sao_simao_h_com_ic95"],
                fmt="o-", color="#922B21", capsize=4, linewidth=2.1, label="LDC São Simão — Com coordenação")
    ax.errorbar(x, df_res["fila_media_pederneiras_h_sem"], yerr=df_res["fila_media_pederneiras_h_sem_ic95"],
                fmt="s--", color="#2980B9", capsize=4, linewidth=1.8, label="LDC Pederneiras — Sem coordenação")
    ax.errorbar(x, df_res["fila_media_pederneiras_h_com"], yerr=df_res["fila_media_pederneiras_h_com_ic95"],
                fmt="s-", color="#1F618D", capsize=4, linewidth=2.1, label="LDC Pederneiras — Com coordenação")
    ax.set_title("Sensibilidade da Fila Média nos Terminais à Vazão Operacional")
    ax.set_xlabel("Vazão nominal nos terminais (t/h)")
    ax.set_ylabel("Tempo médio de espera em fila (h)")
    ax.set_xticks(x)
    ax.legend()
    fig.tight_layout()
    arq1 = str(pasta / "01_filas_terminais_vs_vazao.png")
    fig.savefig(arq1, dpi=300)
    plt.close(fig)
    arquivos.append(arq1)

    # --- Figura 2: Deslocamento do gargalo — Ocupação (%) Terminais vs Eclusas ---
    fig, ax = plt.subplots(figsize=(8.6, 4.9))
    ax.plot(x, df_res["util_sao_simao_pct_com"], "o-", color="#C0392B", linewidth=2.1,
            label="Terminal LDC São Simão (Com coord.)")
    ax.plot(x, df_res["util_pederneiras_pct_com"], "s-", color="#2980B9", linewidth=2.0,
            label="Terminal LDC Pederneiras (Com coord.)")
    ax.plot(x, df_res["util_nova_avanhandava_pct_sem"], "^--", color="#D68910", linewidth=1.6, alpha=0.85,
            label="Eclusa Nova Avanhandava (Sem coord.)")
    ax.plot(x, df_res["util_nova_avanhandava_pct_com"], "^-", color="#B9770E", linewidth=2.2,
            label="Eclusa Nova Avanhandava (Com coord.)")
    ax.plot(x, df_res["util_promissao_pct_com"], "d-", color="#1E8449", linewidth=2.0,
            label="Eclusa Promissão (Com coord.)")
    ax.set_title("Deslocamento do Gargalo: Taxa de Ocupação dos Terminais vs. Eclusas")
    ax.set_xlabel("Vazão nominal nos terminais (t/h)")
    ax.set_ylabel("Taxa de ocupação no horizonte (%)")
    ax.set_xticks(x)
    ax.legend(ncol=2, fontsize=9.2)
    fig.tight_layout()
    arq2 = str(pasta / "02_deslocamento_gargalo_utilizacao.png")
    fig.savefig(arq2, dpi=300)
    plt.close(fig)
    arquivos.append(arq2)

    # --- Figura 3: Painel duplo — Tempo médio de ciclo (h) e Horizonte concluído (dias) ---
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.2, 4.6))
    ax1.errorbar(x, df_res["ciclo_medio_h_sem_media"], yerr=df_res["ciclo_medio_h_sem_ic95"],
                 fmt="o--", color="#7F8C8D", capsize=4, linewidth=1.8, label="Sem coordenação")
    ax1.errorbar(x, df_res["ciclo_medio_h_com_media"], yerr=df_res["ciclo_medio_h_com_ic95"],
                 fmt="o-", color="#1F618D", capsize=4, linewidth=2.1, label="Com coordenação")
    ax1.set_title("Tempo Médio de Ciclo da Frota")
    ax1.set_xlabel("Vazão nos terminais (t/h)")
    ax1.set_ylabel("Tempo médio de ciclo (h)")
    ax1.set_xticks(x)
    ax1.legend()

    ax2.errorbar(x, df_res["horizonte_dias_sem_media"], yerr=df_res["horizonte_dias_sem_ic95"],
                 fmt="s--", color="#7F8C8D", capsize=4, linewidth=1.8, label="Sem coordenação")
    ax2.errorbar(x, df_res["horizonte_dias_com_media"], yerr=df_res["horizonte_dias_com_ic95"],
                 fmt="s-", color="#1E8449", capsize=4, linewidth=2.1, label="Com coordenação")
    if ano_todo:
        ax2.axhline(334.0, color="#C0392B", linestyle=":", linewidth=1.6, label="Limite calendário fev–dez (334 d)")
    ax2.set_title("Horizonte para Escoar a Demanda")
    ax2.set_xlabel("Vazão nos terminais (t/h)")
    ax2.set_ylabel("Horizonte total concluído (dias)")
    ax2.set_xticks(x)
    ax2.legend()
    fig.tight_layout()
    arq3 = str(pasta / "03_ciclo_e_horizonte_vs_vazao.png")
    fig.savefig(arq3, dpi=300)
    plt.close(fig)
    arquivos.append(arq3)

    # --- Figura 4: Painel duplo — Fila em eclusas (SEM vs COM) e Economia da coordenação ---
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.2, 4.6))
    ax1.errorbar(x, df_res["fila_eclusas_total_h_sem"], yerr=df_res["fila_eclusas_total_h_sem_ic95"],
                 fmt="o--", color="#C0392B", capsize=4, linewidth=1.9, label="Sem coordenação")
    ax1.errorbar(x, df_res["fila_eclusas_total_h_com"], yerr=df_res["fila_eclusas_total_h_com_ic95"],
                 fmt="o-", color="#1E8449", capsize=4, linewidth=2.1, label="Com coordenação")
    ax1.set_title("Fila Acumulada nas Eclusas")
    ax1.set_xlabel("Vazão nos terminais (t/h)")
    ax1.set_ylabel("Espera total em fila nas eclusas (h)")
    ax1.set_xticks(x)
    ax1.legend()

    ax2.errorbar(x, df_res["eclusagens_economizadas_media"], yerr=df_res["eclusagens_economizadas_ic95"],
                 fmt="^-", color="#1F618D", capsize=4, linewidth=2.1, label="Eclusagens economizadas (SEM - COM)")
    ax2.errorbar(x, df_res["pareamentos_com_media"], yerr=df_res["pareamentos_com_ic95"],
                 fmt="d-", color="#8E44AD", capsize=4, linewidth=1.9, label="Pareamentos realizados (COM)")
    ax2.set_title("Efetividade da Coordenação por Vazão")
    ax2.set_xlabel("Vazão nos terminais (t/h)")
    ax2.set_ylabel("Quantidade no horizonte simulado")
    ax2.set_xticks(x)
    ax2.legend()
    fig.tight_layout()
    arq4 = str(pasta / "04_impacto_coordenacao_vs_vazao.png")
    fig.savefig(arq4, dpi=300)
    plt.close(fig)
    arquivos.append(arq4)

    return arquivos


# ------------------------------------------------------------------------------------------ execução principal
def rodar_experimento_sensibilidade(
    vazoes: tuple[float, ...] = VAZOES_PADRAO,
    n_replicacoes: int = 10,
    ano_todo: bool = True,
    semente_inicial: int = 1,
    estocastico: bool = True,
    paralelo: bool = True,
    caminho_xlsx_saida: Optional[str] = None,
    pasta_graficos: Optional[str] = None,
) -> tuple[dict[str, pd.DataFrame], list[str]]:
    """Orquestra a análise de sensibilidade completa, exporta a planilha Excel e gera os gráficos 300 dpi."""
    gpkg = _gpkg_mais_recente()
    grafo = carregar_grafo(gpkg)

    xlsx_cenario = (
        "dados/entrada_demanda_2025.xlsx"
        if ano_todo
        else "dados/entrada_sensibilidade_fev_tmp.xlsx"
    )
    meses = None if ano_todo else (2,)
    gerar_planilha_cenario_2025(xlsx_cenario, grafo, meses=meses)

    aq_extra_s = None
    usar_pool = paralelo and len(vazoes) > 1
    tarefas = [
        (float(v), gpkg, xlsx_cenario, n_replicacoes, semente_inicial, estocastico, aq_extra_s, not usar_pool)
        for v in vazoes
    ]

    rot_h = "ANO COMPLETO 2025 (fev–dez, 2,04 Mt)" if ano_todo else "FEVEREIRO 2025 (amostra rápida)"
    print(f"=== ANÁLISE DE SENSIBILIDADE DA VAZÃO NOS TERMINAIS — {rot_h} ===", flush=True)
    print(f"Níveis simétricos (t/h): {[int(v) for v in vazoes]} | Replicações MC por cenário (SEM e COM): N={n_replicacoes}",
          flush=True)

    t_ini = time.time()
    resultados: dict[float, dict] = {}
    if usar_pool:
        n_workers = min(len(tarefas), max(1, (os.cpu_count() or 2) - 2))
        print(f"Executando os {len(tarefas)} níveis em paralelo ({n_workers} processos)...", flush=True)
        with ProcessPoolExecutor(max_workers=n_workers) as pool:
            futuros = {pool.submit(_executar_nivel_worker, t): t[0] for t in tarefas}
            for fut in as_completed(futuros):
                v, ab, dur_s = fut.result()
                resultados[v] = ab
                es0 = ab["sem_coordenacao"]["estatisticas"]
                es1 = ab["com_coordenacao"]["estatisticas"]
                d = ab["estatisticas_delta"]
                print(
                    f"  [OK vazão={int(v):4d} t/h | {dur_s:5.1f}s] "
                    f"dias: {es0['tempo_total_dias']['media']:.2f}->{es1['tempo_total_dias']['media']:.2f} | "
                    f"ciclo: {es0['tempo_ciclo_medio_h']['media']:.1f}->{es1['tempo_ciclo_medio_h']['media']:.1f} h | "
                    f"ecl econ: {d['eclusagens_economizadas']['media']:.1f}",
                    flush=True,
                )
    else:
        for t in tarefas:
            v, ab, dur_s = _executar_nivel_worker(t)
            resultados[v] = ab
            print(f"  [OK vazão={int(v):4d} t/h | {dur_s:5.1f}s]", flush=True)

    if not ano_todo and Path(xlsx_cenario).exists():
        Path(xlsx_cenario).unlink(missing_ok=True)

    dfs = consolidar_resultados_sensibilidade(resultados, ano_todo=ano_todo,
                                              n_replicacoes=n_replicacoes, estocastico=estocastico)
    arq_xlsx = caminho_xlsx_saida or (
        "saidas/sensibilidade_vazao_2025.xlsx" if ano_todo else "saidas/sensibilidade_vazao_fev_2025.xlsx"
    )
    dir_graf = pasta_graficos or (
        "saidas/graficos_sensibilidade" if ano_todo else "saidas/graficos_sensibilidade_fev"
    )
    exportar_sensibilidade_xlsx(dfs, arq_xlsx)
    arqs_png = gerar_graficos_png(dfs["resumo_comparativo"], dir_graf, ano_todo=ano_todo)

    print(f"\nTempo total de processamento: {time.time() - t_ini:.1f} s", flush=True)
    print("\n=== TABELA RESUMO (COM COORDENAÇÃO vs. GANHO PAREADO SEM - COM) ===", flush=True)
    print(dfs["tabela_tcc_formatada"].to_string(index=False), flush=True)
    print("\n=== GANHOS PAREADOS DA COORDENAÇÃO (SEM - COM, média ± IC 95%) ===", flush=True)
    print(dfs["ganhos_coordenacao_tcc"].to_string(index=False), flush=True)
    print(f"\nPlanilha exportada: {arq_xlsx}", flush=True)
    print("Gráficos 300 dpi gerados:", flush=True)
    for p in arqs_png:
        print(f"  - {p}", flush=True)
    return dfs, arqs_png


if __name__ == "__main__":
    ano_todo_cli = "--fev" not in sys.argv
    paralelo_cli = "--sequencial" not in sys.argv
    estocastico_cli = "--deterministico" not in sys.argv
    n_rep_cli = next((int(a.split("=", 1)[1]) for a in sys.argv if a.startswith("--replicacoes=")),
                     10 if estocastico_cli else 1)
    pasta_cli = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--pasta-saida=")), None)
    vazoes_cli = next(
        (tuple(float(x) for x in a.split("=", 1)[1].split(",") if x.strip())
         for a in sys.argv if a.startswith("--vazoes=")),
        VAZOES_PADRAO,
    )
    arq_xlsx_cli = str(Path(pasta_cli) / "sensibilidade_vazao_2025.xlsx") if pasta_cli else None
    pasta_graf_cli = str(Path(pasta_cli) / "graficos") if pasta_cli else None
    rodar_experimento_sensibilidade(
        vazoes=vazoes_cli,
        n_replicacoes=n_rep_cli,
        ano_todo=ano_todo_cli,
        estocastico=estocastico_cli,
        paralelo=paralelo_cli,
        caminho_xlsx_saida=arq_xlsx_cli,
        pasta_graficos=pasta_graf_cli,
    )
