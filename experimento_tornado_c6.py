"""Etapa 4 (C6) — Análise de Sensibilidade OAT (±20%) e Diagrama de Tornado (modo determinístico).

Perturba cada parâmetro em ±20% (One-At-a-Time) em torno do Cenário Base 2025 (`diario`,
`partida_escalonada = nao`, `aquecimento = 0`, `estocastico = False`), rodando pares SEM e COM
coordenação para gerar dois Diagramas de Tornado:
  1. Impacto no ciclo médio (h) e na utilização máxima de eclusa (EST36, COM coordenação);
  2. Impacto no ganho líquido da coordenação (redução de fila total e eclusagens economizadas).

Uso:
    python experimento_tornado_c6.py
    python experimento_tornado_c6.py --pasta-saida=saidas/etapa_4_c6
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, as_completed
import copy
import os
from pathlib import Path
import sys
import time

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

from exemplo_demanda_2025 import _gpkg_mais_recente, gerar_planilha_cenario_2025
from experimento_frota_c4 import gerar_planilha_frota
from htp import carregar_entrada, carregar_grafo, comparar_ab, rodar_entrada
from htp.estocastico import extrair_metricas_replicacao

PARAMETROS_OAT: tuple[tuple[str, str], ...] = (
    ("vel_carregado", "Velocidade carregado (±20%)"),
    ("vel_vazio", "Velocidade vazio (±20%)"),
    ("eclusa_enchimento", "Enchimento de eclusas (±20%)"),
    ("eclusa_portao", "Tempo de portão eclusas (±20%)"),
    ("amarracao", "Tempos de amarração (±20%)"),
    ("terminal_tampa", "Tampar/destampar barcaças (±20%)"),
    ("vazao_berco", "Vazão dos berços (±20%)"),
    ("frota", "Tamanho da frota (14 vs 20)"),
    ("janela_coord", "Janela de coordenação W (±20%)"),
    ("janela_zona", "Janela de zona crítica (±20%)"),
)


def aplicar_perturbacao(ent, chave: str, fator: float) -> None:
    """Aplica perturbação multiplicativa `fator` (0.8 ou 1.2) sobre o parâmetro `chave` em `ent`."""
    p = ent.parametros
    if chave == "vel_carregado":
        p.vel_carregado_nos *= fator
    elif chave == "vel_vazio":
        p.vel_vazio_nos *= fator
    elif chave == "eclusa_enchimento":
        p.eclusa_fator_enchimento *= fator
    elif chave == "eclusa_portao":
        p.eclusa_portao_montante_s *= fator
        p.eclusa_portao_jusante_s *= fator
    elif chave == "amarracao":
        p.eclusa_amarracao_montante_s *= fator
        p.eclusa_amarracao_jusante_s *= fator
        p.amarracao_espera_s *= fator
        p.terminal_desamarrar_s *= fator
        p.terminal_amarrar_comboio_s *= fator
    elif chave == "terminal_tampa":
        p.terminal_destampar_s *= fator
        p.terminal_tampar_s *= fator
    elif chave == "vazao_berco":
        for cfg in ent.terminais.values():
            cfg.vazao_t_h *= fator
    elif chave == "janela_coord":
        p.janela_coordenacao_s *= fator
    elif chave == "janela_zona":
        p.janela_zona_s *= fator
    elif chave != "frota":
        raise ValueError(f"Parâmetro OAT desconhecido: {chave}")


def _worker(tarefa: tuple) -> tuple[str, str, dict, float]:
    chave, nivel, fator, xlsx, gpkg = tarefa
    t0 = time.time()
    grafo = carregar_grafo(gpkg)
    ent_sem = carregar_entrada(xlsx, grafo)
    if chave not in ("base", "frota"):
        aplicar_perturbacao(ent_sem, chave, fator)
    ent_com = copy.deepcopy(ent_sem)
    ctx_sem = rodar_entrada(grafo, ent_sem, coordenacao=False, estocastico=False)
    ctx_com = rodar_entrada(grafo, ent_com, coordenacao=True, estocastico=False)
    k_sem, k_com = ctx_sem.kpis(), ctx_com.kpis()
    ab = comparar_ab(ctx_sem, ctx_com)
    m_sem = extrair_metricas_replicacao(k_sem)
    m_com = extrair_metricas_replicacao(k_com)
    est_com = k_com["estruturas"]
    util_est36 = float(est_com.get("EST36", {}).get("utilizacao", 0.0))
    return chave, nivel, {
        "ciclo_com_h": m_com["tempo_ciclo_medio_h"],
        "util_est36_com": util_est36,
        "fila_economizada_h": m_sem["fila_total_h"] - m_com["fila_total_h"],
        "eclusagens_economizadas": float(ab["delta"]["eclusagens_economizadas"]),
        "horizonte_com_d": m_com["tempo_total_dias"],
        "pareamentos": m_com["n_pareamentos"],
    }, time.time() - t0


def consolidar(resultados: dict[tuple[str, str], dict]) -> dict[str, pd.DataFrame]:
    base = resultados[("base", "base")]
    linhas_pontos, linhas_tornado = [], []
    for (chave, nivel), r in sorted(resultados.items()):
        linhas_pontos.append({"parametro": chave, "nivel": nivel, **r})
    for chave, rotulo in PARAMETROS_OAT:
        rb, ra = resultados[(chave, "-20%")], resultados[(chave, "+20%")]
        row = {"parametro": chave, "rotulo": rotulo}
        for met in ("ciclo_com_h", "util_est36_com", "fila_economizada_h", "eclusagens_economizadas"):
            row[f"{met}_base"] = base[met]
            row[f"{met}_baixo"] = rb[met]
            row[f"{met}_alto"] = ra[met]
            row[f"{met}_amplitude"] = abs(ra[met] - rb[met])
        linhas_tornado.append(row)
    df_t = pd.DataFrame(linhas_tornado).sort_values("ciclo_com_h_amplitude", ascending=False).reset_index(drop=True)
    return {"tornado": df_t, "pontos": pd.DataFrame(linhas_pontos)}


def gerar_grafico(df_t: pd.DataFrame, pasta: Path) -> str:
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15, 6.2))
    def plot_tornado(ax, col_base, col_b, col_a, titulo, xlab, escala=1.0):
        d = df_t.sort_values(f"{col_base.replace('_base', '')}_amplitude", ascending=True)
        y = list(range(len(d)))
        base = d[col_base].iloc[0] * escala
        b = d[col_b] * escala - base
        a = d[col_a] * escala - base
        ax.barh(y, b, color="#1f77b4", alpha=0.85, label="-20%")
        ax.barh(y, a, color="#d62728", alpha=0.85, label="+20%")
        ax.axvline(0, color="black", lw=1)
        ax.set_yticks(y, d["rotulo"], fontsize=8.5)
        ax.set_xlabel(xlab); ax.set_title(titulo); ax.grid(axis="x", alpha=0.3); ax.legend(fontsize=8)
    plot_tornado(ax1, "ciclo_com_h_base", "ciclo_com_h_baixo", "ciclo_com_h_alto",
                 "(a) Impacto no ciclo médio (COM coordenação)", "variação frente à base (h)")
    plot_tornado(ax2, "fila_economizada_h_base", "fila_economizada_h_baixo", "fila_economizada_h_alto",
                 "(b) Impacto na fila economizada (SEM − COM)", "variação frente à base (h/ano)")
    fig.suptitle("C6 — Diagrama de Tornado OAT (±20%, cenário base diário determinístico)")
    fig.tight_layout()
    arq = pasta / "c6_tornado.png"
    fig.savefig(arq, dpi=150)
    plt.close(fig)
    return str(arq)


def rodar(pasta_saida: str = "saidas/etapa_4_c6", paralelo: bool = True) -> dict:
    pasta = Path(pasta_saida)
    (pasta / "entradas").mkdir(parents=True, exist_ok=True)
    gpkg = _gpkg_mais_recente()
    g0 = carregar_grafo(gpkg)
    xlsx_base = str(pasta / "entradas" / "base_2025.xlsx")
    xlsx_f14 = str(pasta / "entradas" / "frota_14.xlsx")
    xlsx_f20 = str(pasta / "entradas" / "frota_20.xlsx")
    gerar_planilha_cenario_2025(xlsx_base, g0, meses=None)
    gerar_planilha_frota(xlsx_f14, g0, 14)
    gerar_planilha_frota(xlsx_f20, g0, 20)

    tarefas = [("base", "base", 1.0, xlsx_base, gpkg)]
    for ch, _ in PARAMETROS_OAT:
        if ch == "frota":
            tarefas.append((ch, "-20%", 0.8, xlsx_f14, gpkg))
            tarefas.append((ch, "+20%", 1.2, xlsx_f20, gpkg))
        else:
            tarefas.append((ch, "-20%", 0.8, xlsx_base, gpkg))
            tarefas.append((ch, "+20%", 1.2, xlsx_base, gpkg))

    print(f"=== C6 — TORNADO OAT (±20%, determinístico): {len(tarefas)} pontos x 2 (SEM/COM) ===", flush=True)
    resultados = {}
    if paralelo:
        with ProcessPoolExecutor(max_workers=max(1, min(len(tarefas), os.cpu_count() or 2))) as ex:
            futs = [ex.submit(_worker, t) for t in tarefas]
            for k, f in enumerate(as_completed(futs), start=1):
                ch, nv, res, dur = f.result()
                resultados[(ch, nv)] = res
                print(f"  [{k}/{len(tarefas)}] {ch:<18} {nv:<5} ({dur:.1f}s) | ciclo={res['ciclo_com_h']:.2f} h | "
                      f"fila_econ={res['fila_economizada_h']:.1f} h", flush=True)
    else:
        for t in tarefas:
            ch, nv, res, _ = _worker(t)
            resultados[(ch, nv)] = res

    dfs = consolidar(resultados)
    arq_xlsx = pasta / "tornado_c6_2025.xlsx"
    with pd.ExcelWriter(arq_xlsx, engine="openpyxl") as w:
        for aba, df in dfs.items():
            df.to_excel(w, sheet_name=aba, index=False)
    graf = gerar_grafico(dfs["tornado"], pasta)
    print(f"\nExcel: {arq_xlsx}\nGráfico: {graf}")
    return {"dfs": dfs, "xlsx": str(arq_xlsx), "grafico": graf}


if __name__ == "__main__":
    _arg = lambda k, d: next((a.split("=", 1)[1] for a in sys.argv if a.startswith(f"--{k}=")), d)
    rodar(pasta_saida=_arg("pasta-saida", "saidas/etapa_4_c6"), paralelo="--sequencial" not in sys.argv)
