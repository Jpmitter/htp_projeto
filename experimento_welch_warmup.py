"""C9 — Diagnóstico de warm-up pelo método de Welch em cenário estacionário diagnóstico.

Motivação: a demanda real de 2025 é fortemente sazonal e a simulação é terminante (fev–dez); por isso o
transiente inicial NÃO pode ser identificado na série real (sazonalidade e transiente se confundem).
Este experimento usa um cenário DIAGNÓSTICO ESTACIONÁRIO: mesma frota/rota/parâmetros do cenário base, mas
com demanda mensal CONSTANTE, igual à média mensal de 2025 (por produto, fev–dez), sem descarte de aquecimento.

Procedimento (Welch, 1983; Law & Kelton):
  1. Para cada replicação i = 1..N (sementes comuns entre os dois modos de partida), coleta a série
     Y_i(j) = tempo de ciclo (h) da j-ésima viagem CHEIA concluída (ordem de conclusão).
  2. Média entre replicações: Ybar(j) = (1/N) * sum_i Y_i(j)   (j = 1..m, m = min_i n_i).
  3. Média móvel de janela w: Ybar_w(j) = média simétrica (janela encolhida para j <= w). Como a demanda é
     liberada em lote mensal, a série é CICLO-ESTACIONÁRIA (período ≈ viagens/mês); por isso w padrão = período.
  4. Ponto de truncamento = menor j tal que Ybar_w permanece dentro de ±tol da média de regime
     (média de Ybar_w na metade final da curva) para todos os j seguintes.
  5. Welch por BLOCOS mensais (1 bloco = `período` viagens): remove a oscilação intra-mês por construção;
     quantifica o 1º mês vs regime (razão com IC 95% entre replicações).
  6. Compara `partida_escalonada = sim` vs `nao`.

Uso:
    python experimento_welch_warmup.py                       # 10 replicações, w = viagens/mês, tol = 5%
    python experimento_welch_warmup.py --replicacoes=10 --janela=30 --tol=0.05
    python experimento_welch_warmup.py --reanalisar          # reaproveita series_brutas.json (sem re-simular)
    python experimento_welch_warmup.py --sequencial          # sem multiprocessamento
    python experimento_welch_warmup.py --pasta-saida=saidas/etapa_2_welch
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, as_completed
import json
import os
from pathlib import Path
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

from exemplo_demanda_2025 import _gpkg_mais_recente, gerar_planilha_cenario_2025
from htp import carregar_entrada, carregar_grafo, ler_demanda_hidrovia_xlsx, preencher_aba_demanda, rodar_entrada
from htp.estocastico import resumo_estatistico

MESES_ESTACIONARIO = tuple(range(2, 13))          # fev–dez (11 meses), igual ao cenário base 2025


# ------------------------------------------------------------------------------------------ cenário estacionário
def gerar_planilha_estacionaria(caminho_xlsx: str, grafo, modo_despacho: str = "diario") -> dict:
    """Gera a planilha do cenário base 2025 e substitui a aba Demanda por volume mensal CONSTANTE (média 2025)."""
    gerar_planilha_cenario_2025(caminho_xlsx, grafo, modo_despacho=modo_despacho)
    dados = [x for x in ler_demanda_hidrovia_xlsx("Demanda/CARGA-HIDROVIA-TIETE-2025-jan-dez.xlsx")
             if x[0] in MESES_ESTACIONARIO]
    por_prod: dict[str, list[float]] = {}
    for _, prod, vol in dados:
        por_prod.setdefault(prod, []).append(vol)
    media_prod = {p: sum(v) / len(MESES_ESTACIONARIO) for p, v in por_prod.items()}     # meses sem volume contam 0
    linhas = [{
        "mes": m, "origem": "Terminal LDC Sao Simao", "destino": "Terminal LDC Pederneiras", "produto": p,
        "volume_t": round(v, 4), "empresa": None,
        "observacao": "C9: demanda estacionária = média mensal 2025 (fev–dez)",
    } for m in MESES_ESTACIONARIO for p, v in sorted(media_prod.items())]
    preencher_aba_demanda(caminho_xlsx, linhas)
    return {"media_mensal_por_produto_t": media_prod, "volume_total_t": sum(media_prod.values()) * len(MESES_ESTACIONARIO)}


# ------------------------------------------------------------------------------------------ execução de 1 replicação
def _rodar_replicacao(tarefa: tuple) -> tuple[bool, int, list[tuple[float, float]]]:
    """Worker (top-level para multiprocessing). Retorna (escalonada, semente, [(ciclo_h, dia_fim), ...] por conclusão)."""
    xlsx, gpkg, escalonada, semente = tarefa
    grafo = carregar_grafo(gpkg)
    ent = carregar_entrada(xlsx, grafo)
    ent.parametros.semente = semente
    ent.parametros.aquecimento_s = 0.0                       # NENHUM descarte: o objetivo é enxergar o transiente
    ctx = rodar_entrada(grafo, ent, estocastico=True, partida_escalonada=escalonada)
    inicios = {e.detalhes["viagem_id"]: e for e in ctx.log.do_tipo("inicio_viagem")}
    fins = sorted(ctx.log.do_tipo("fim_viagem"), key=lambda e: e.t)
    serie = []
    for f in fins:
        ini = inicios.get(f.detalhes.get("viagem_id"))
        if ini is None or ini.detalhes.get("parcial"):       # viagens parciais (resíduo mensal) fora da série
            continue
        serie.append(((f.t - ini.t) / 3600.0, f.t / 86400.0))
    return escalonada, semente, serie


# ------------------------------------------------------------------------------------------ método de Welch
def media_movel_welch(y: list[float], w: int) -> list[float]:
    """Média móvel de Welch: janela simétrica de 2j-1 pontos para j <= w e de 2w+1 depois; retorna j = 1..m-w."""
    m = len(y)
    saida = []
    for j in range(m - w):
        k = min(j, w)
        janela = y[j - k: j + k + 1]
        saida.append(sum(janela) / len(janela))
    return saida


def ponto_truncamento(curva: list[float], tol: float) -> tuple[int, float]:
    """Menor índice (1-based) após o qual a curva fica dentro de ±tol da média de regime (metade final)."""
    metade = curva[len(curva) // 2:]
    regime = sum(metade) / len(metade)
    fora = [j for j, v in enumerate(curva) if abs(v - regime) > tol * regime]
    return (fora[-1] + 2 if fora else 1), regime


def analisar_modo(series: list[list[tuple[float, float]]], janela: int | None, tol: float, periodo: int) -> dict:
    """Welch por índice de viagem (janela >= período) e Welch por BLOCOS de `periodo` viagens (≈ 1 mês de demanda).

    A demanda mensal é liberada em lote às 00:00 do dia 1º; mesmo com volume constante, o ciclo por viagem é
    CICLO-ESTACIONÁRIO com período ≈ viagens/mês. Logo a média móvel precisa cobrir ciclos inteiros (w >= período)
    e a análise por blocos mensais remove a oscilação intra-mês por construção.
    """
    m = min(len(s) for s in series)
    w = periodo if janela is None else janela
    ciclos = [[s[j][0] for j in range(m)] for s in series]
    dias = [[s[j][1] for j in range(m)] for s in series]
    n = len(series)
    media = [sum(c[j] for c in ciclos) / n for j in range(m)]
    dia_medio = [sum(d[j] for d in dias) / n for j in range(m)]
    curva = media_movel_welch(media, w)
    j_trunc, regime = ponto_truncamento(curva, tol)
    j_trunc_3, _ = ponto_truncamento(curva, 0.03)

    # Welch por blocos (1 bloco = `periodo` viagens consecutivas ≈ 1 mês civil de demanda)
    k_blocos = max(1, m // periodo)
    blocos_rep = [[sum(c[b * periodo:(b + 1) * periodo]) / periodo for b in range(k_blocos)] for c in ciclos]
    blocos_stats = [resumo_estatistico([br[b] for br in blocos_rep]) for b in range(k_blocos)]
    blocos_media = [s["media"] for s in blocos_stats]
    dia_bloco = [sum(dia_medio[b * periodo:(b + 1) * periodo]) / periodo for b in range(k_blocos)]
    b_trunc, regime_blocos = ponto_truncamento(blocos_media, tol)
    b_trunc = min(b_trunc, k_blocos)
    ini_regime = k_blocos // 2
    regime_rep = [sum(br[ini_regime:]) / len(br[ini_regime:]) for br in blocos_rep]
    primeiro = [br[0] for br in blocos_rep]
    razao = [a / b for a, b in zip(primeiro, regime_rep)]
    return {
        "m": m, "n_rep": n, "periodo": periodo, "janela": w, "ciclos": ciclos, "dias": dias,
        "media_bruta": media, "dia_medio": dia_medio,
        "curva": curva, "j_trunc": j_trunc, "j_trunc_3pct": j_trunc_3, "regime_h": regime,
        "dia_trunc": dia_medio[min(j_trunc, m) - 1], "dia_trunc_3pct": dia_medio[min(j_trunc_3, m) - 1],
        "pico_curva_h": max(curva), "j_pico": curva.index(max(curva)) + 1,
        "k_blocos": k_blocos, "blocos_stats": blocos_stats, "blocos_media": blocos_media, "dia_bloco": dia_bloco,
        "b_trunc": b_trunc, "regime_blocos_h": regime_blocos, "dia_trunc_bloco": dia_bloco[b_trunc - 1],
        "primeiro_bloco_h": resumo_estatistico(primeiro), "regime_rep_h": resumo_estatistico(regime_rep),
        "razao_primeiro_regime": resumo_estatistico(razao),
    }


# ------------------------------------------------------------------------------------------ saídas
def exportar(res: dict, meta: dict, pasta: Path) -> list[str]:
    pasta.mkdir(parents=True, exist_ok=True)
    arq_xlsx = pasta / "welch_warmup.xlsx"
    with pd.ExcelWriter(arq_xlsx) as w:
        pd.DataFrame([{"parametro": k, "valor": (str(v) if isinstance(v, dict) else v)}
                      for k, v in meta.items()]).to_excel(w, sheet_name="metadados", index=False)
        linhas = []
        for rot, r in res.items():
            linhas.append({
                "partida_escalonada": rot, "viagens_por_replicacao_m": r["m"], "periodo_viagens_por_mes": r["periodo"],
                "janela_w": r["janela"],
                "viagem_regime_ciclo_h": r["regime_h"],
                "trunc_viagem_j": r["j_trunc"], "trunc_viagem_dia": r["dia_trunc"],
                "trunc_viagem_3pct_j": r["j_trunc_3pct"], "trunc_viagem_3pct_dia": r["dia_trunc_3pct"],
                "pico_curva_h": r["pico_curva_h"], "pico_em_viagem_j": r["j_pico"],
                "blocos_mensais_k": r["k_blocos"], "regime_blocos_h": r["regime_blocos_h"],
                "trunc_bloco_mes_k": r["b_trunc"], "trunc_bloco_dia": r["dia_trunc_bloco"],
                "ciclo_1o_bloco_h_media": r["primeiro_bloco_h"]["media"],
                "ciclo_1o_bloco_h_ic95": r["primeiro_bloco_h"]["ic95_meia_largura"],
                "ciclo_regime_h_media": r["regime_rep_h"]["media"],
                "ciclo_regime_h_ic95": r["regime_rep_h"]["ic95_meia_largura"],
                "razao_1o_bloco_regime_media": r["razao_primeiro_regime"]["media"],
                "razao_1o_bloco_regime_ic95": r["razao_primeiro_regime"]["ic95_meia_largura"],
            })
        pd.DataFrame(linhas).to_excel(w, sheet_name="truncamento", index=False)
        for rot, r in res.items():
            suf = "esc" if rot == "sim" else "nao_esc"
            n_curva = len(r["curva"])
            pd.DataFrame({
                "j": range(1, r["m"] + 1), "dia_medio_conclusao": r["dia_medio"], "ciclo_medio_bruto_h": r["media_bruta"],
                "ciclo_media_movel_welch_h": r["curva"] + [None] * (r["m"] - n_curva),
            }).to_excel(w, sheet_name=f"welch_{suf}", index=False)
            pd.DataFrame([{
                "bloco_mes_k": b + 1, "dia_medio": r["dia_bloco"][b], "ciclo_medio_h": s["media"],
                "ic95_meia_largura_h": s["ic95_meia_largura"], "minimo_h": s["minimo"], "maximo_h": s["maximo"],
            } for b, s in enumerate(r["blocos_stats"])]).to_excel(w, sheet_name=f"blocos_{suf}", index=False)
            wide = {"j": range(1, r["m"] + 1)}
            for i, c in enumerate(r["ciclos"], start=1):
                wide[f"rep_{i}_h"] = c
            pd.DataFrame(wide).to_excel(w, sheet_name=f"ciclos_{suf}", index=False)

    arq_png = pasta / "curva_welch.png"
    cores = {"sim": "tab:blue", "nao": "tab:red"}
    rot_legenda = {"sim": "partida escalonada = sim", "nao": "partida escalonada = não"}
    tol = meta["tolerancia"]
    fig, eixos = plt.subplots(1, 3, figsize=(19, 5.2))
    for ax, (rot, r) in zip(eixos[:2], res.items()):
        xs = list(range(1, r["m"] + 1))
        ax.plot(xs, r["media_bruta"], color="lightgray", lw=0.8, label="média entre replicações (bruta)")
        ax.plot(xs[:len(r["curva"])], r["curva"], color=cores[rot], lw=2,
                label=f"média móvel de Welch (w={r['janela']})")
        ax.axhline(r["regime_h"], color="black", ls=":", lw=1, label=f"regime = {r['regime_h']:.1f} h")
        ax.axhspan(r["regime_h"] * (1 - tol), r["regime_h"] * (1 + tol), color="green", alpha=0.08,
                   label=f"banda ±{tol:.0%}")
        ax.axvline(r["j_trunc"], color="green", ls="--", lw=1.5,
                   label=f"truncamento: viagem {r['j_trunc']} (dia {r['dia_trunc']:.0f})")
        ax.set_title(rot_legenda[rot])
        ax.set_xlabel("índice da viagem concluída (j)")
        ax.set_ylabel("tempo de ciclo médio (h)")
        ax.grid(alpha=0.3)
        ax.legend(fontsize=7)
    ax3 = eixos[2]
    for rot, r in res.items():
        xs = list(range(1, r["k_blocos"] + 1))
        ic = [s["ic95_meia_largura"] for s in r["blocos_stats"]]
        ax3.errorbar(xs, r["blocos_media"], yerr=ic, color=cores[rot], marker="o", capsize=3, lw=1.8,
                     label=f"{rot_legenda[rot]} (trunc.: mês {r['b_trunc']})")
    ref = res["sim"]["regime_blocos_h"]
    ax3.axhspan(ref * (1 - tol), ref * (1 + tol), color="green", alpha=0.08, label=f"banda ±{tol:.0%} (escalonada)")
    ax3.set_title("Welch por blocos mensais (período = viagens/mês)")
    ax3.set_xlabel("bloco k (≈ mês de demanda)")
    ax3.set_ylabel("tempo de ciclo médio (h)")
    ax3.grid(alpha=0.3)
    ax3.legend(fontsize=7)
    fig.suptitle(f"C9 — Método de Welch (cenário estacionário diagnóstico, despacho={meta['modo_despacho']}, "
                 f"{meta['n_replicacoes']} replicações, sem descarte)")
    fig.tight_layout()
    fig.savefig(arq_png, dpi=150)
    plt.close(fig)
    return [str(arq_xlsx), str(arq_png)]


def imprimir(res: dict, meta: dict) -> None:
    print(f"\n=== C9 — WELCH (estacionário, despacho={meta['modo_despacho']}, "
          f"N={meta['n_replicacoes']}, tol=±{meta['tolerancia']:.0%}) ===")
    print(f"Demanda estacionária: {meta['volume_total_t']:,.0f} t em {len(MESES_ESTACIONARIO)} meses "
          f"({', '.join(f'{p}={v:,.0f} t/mês' for p, v in meta['media_mensal_por_produto_t'].items())})")
    for rot, r in res.items():
        nome = "ESCALONADA" if rot == "sim" else "NÃO escalonada"
        print(f"\n  Partida {nome}: m={r['m']} viagens cheias/replicação | período={r['periodo']} viagens/mês | w={r['janela']}")
        print(f"    [por viagem] regime={r['regime_h']:.1f} h | pico={r['pico_curva_h']:.1f} h (viagem {r['j_pico']}) | "
              f"truncamento ±{meta['tolerancia']:.0%}: viagem {r['j_trunc']} (~dia {r['dia_trunc']:.1f}) | "
              f"±3%: viagem {r['j_trunc_3pct']} (~dia {r['dia_trunc_3pct']:.1f})")
        s, g, rg = r["primeiro_bloco_h"], r["razao_primeiro_regime"], r["regime_rep_h"]
        print(f"    [por bloco mensal] truncamento: mês {r['b_trunc']} (~dia {r['dia_trunc_bloco']:.1f}) | "
              f"1º mês={s['media']:.1f} ± {s['ic95_meia_largura']:.1f} h vs regime={rg['media']:.1f} ± {rg['ic95_meia_largura']:.1f} h | "
              f"razão={g['media']:.3f} ± {g['ic95_meia_largura']:.3f}")
        print("    ciclo médio por mês (h): " + " ".join(f"{x:.0f}" for x in r["blocos_media"]))


# ------------------------------------------------------------------------------------------ principal
def rodar(n_rep: int = 10, janela: int | None = None, tol: float = 0.05, paralelo: bool = True,
          pasta_saida: str = "saidas/etapa_2_welch", semente_inicial: int = 1, reanalisar: bool = False,
          modo_despacho: str = "diario") -> dict:
    pasta = Path(pasta_saida)
    pasta.mkdir(parents=True, exist_ok=True)
    gpkg = _gpkg_mais_recente()
    xlsx = str(pasta / "entrada_estacionaria.xlsx")
    info = gerar_planilha_estacionaria(xlsx, carregar_grafo(gpkg), modo_despacho=modo_despacho)
    ent0 = carregar_entrada(xlsx, carregar_grafo(gpkg))
    n_frota = len(ent0.comboios)
    cache = pasta / "series_brutas.json"

    series: dict[bool, dict[int, list]] = {True: {}, False: {}}
    if reanalisar and cache.exists():
        bruto = json.loads(cache.read_text(encoding="utf-8"))
        for esc, d in bruto.items():
            series[esc == "sim"] = {int(s): [tuple(x) for x in v] for s, v in d.items()}
        print(f"  Séries carregadas de {cache} (sem re-simular)")
    else:
        tarefas = [(xlsx, gpkg, esc, semente_inicial + i) for esc in (True, False) for i in range(n_rep)]
        if paralelo:
            with ProcessPoolExecutor(max_workers=max(1, min(os.cpu_count() or 2, 8))) as ex:
                futs = [ex.submit(_rodar_replicacao, t) for t in tarefas]
                for k, f in enumerate(as_completed(futs), start=1):
                    esc, sem, s = f.result()
                    series[esc][sem] = s
                    print(f"  [{k}/{len(tarefas)}] escalonada={'sim' if esc else 'nao'} semente={sem}: {len(s)} viagens", flush=True)
        else:
            for k, t in enumerate(tarefas, start=1):
                esc, sem, s = _rodar_replicacao(t)
                series[esc][sem] = s
                print(f"  [{k}/{len(tarefas)}] escalonada={'sim' if esc else 'nao'} semente={sem}: {len(s)} viagens", flush=True)
        cache.write_text(json.dumps({("sim" if e else "nao"): {str(s): v for s, v in d.items()}
                                     for e, d in series.items()}), encoding="utf-8")

    m_min = min(len(s) for d in series.values() for s in d.values())
    periodo = max(1, round(m_min / len(MESES_ESTACIONARIO)))           # viagens cheias por mês de demanda
    res = {"sim": analisar_modo([series[True][k] for k in sorted(series[True])], janela, tol, periodo),
           "nao": analisar_modo([series[False][k] for k in sorted(series[False])], janela, tol, periodo)}
    meta = {
        "n_replicacoes": len(series[True]), "semente_inicial": semente_inicial, "janela_w": res["sim"]["janela"],
        "periodo_viagens_por_mes": periodo, "tolerancia": tol,
        "n_comboios_frota": n_frota, "coordenacao_ativa": True, "estocastico_ativo": True, "aquecimento_aplicado_s": 0.0,
        "modo_despacho": ent0.parametros.modo_despacho,
        "serie": "tempo de ciclo (h) da j-ésima viagem cheia concluída (parciais excluídas)",
        "demanda": "estacionária: média mensal 2025 por produto, fev–dez (volume constante por mês)",
        "granularidade_demanda": "mensal", **info,
    }
    arquivos = exportar(res, meta, pasta)
    imprimir(res, meta)
    print("\nArquivos:", *arquivos, sep="\n  ")
    return {"res": res, "meta": meta, "arquivos": arquivos}


if __name__ == "__main__":
    _arg = lambda nome, padrao: next((a.split("=", 1)[1] for a in sys.argv if a.startswith(f"--{nome}=")), padrao)
    _j = _arg("janela", None)
    rodar(n_rep=int(_arg("replicacoes", 10)), janela=None if _j is None else int(_j), tol=float(_arg("tol", 0.05)),
          paralelo="--sequencial" not in sys.argv, pasta_saida=_arg("pasta-saida", "saidas/etapa_2_welch"),
          reanalisar="--reanalisar" in sys.argv, modo_despacho=_arg("modo-despacho", "diario"))
