"""Passo a passo RESUMIDO e legível do que cada comboio faz, com o tempo de cada processo e o cálculo da fila.

Saída: `saidas/<base>_resumo.txt` (um bloco por comboio, em ordem cronológica).

Como ler cada linha:
    d02 04:36 | Eclusa de Barra Bonita | DESMEMBRA em 2 grupos (3 passagens) | [amarração 2min]

Como a FILA é calculada (vale para eclusas, pontes/canais e terminais):
    fila = (instante em que o comboio é AUTORIZADO a usar a estrutura) − (instante em que PEDIU a estrutura,
           isto é, chegou ao ponto de espera dela).
    Inclui o tempo amarrado esperando a vez, as amarrações na fila e o tempo até a estrutura ficar livre.
    Fila 0 = a estrutura estava livre quando o comboio chegou.

Uso:
    python exemplo_passo_a_passo.py                  # 17 comboios, fev/2025, com coordenação
    python exemplo_passo_a_passo.py --sem-coord
    python exemplo_passo_a_passo.py --comboios=LDC_A1,EGTM1
"""
import sys
from pathlib import Path

import pandas as pd

from exemplo_demanda_2025 import _gpkg_mais_recente, gerar_planilha_cenario_2025
from htp import carregar_entrada, carregar_grafo, rodar_entrada


def fmt_t(t_s: float) -> str:
    """Instante absoluto: `d02 04:36` (dia desde o início da simulação, hora:minuto)."""
    d, resto = divmod(float(t_s), 86400)
    h, resto = divmod(resto, 3600)
    return f"d{int(d):02d} {int(h):02d}:{int(resto // 60):02d}"


def fmt_dur(s: float) -> str:
    """Duração legível: `45s`, `2min`, `3h00`, `1d 04h`."""
    s = float(s)
    if s < 90:
        return f"{s:.0f}s"
    if s < 3600:
        return f"{s / 60:.0f}min"
    if s < 86400:
        return f"{int(s // 3600)}h{int(s % 3600 // 60):02d}"
    return f"{int(s // 86400)}d {int(s % 86400 // 3600):02d}h"


def _num(v, default=0.0) -> float:
    return float(v) if pd.notna(v) else default


def exportar_passo_a_passo(ctx, base: str, titulo: str, filtro=None) -> str:
    """Grava `<base>_resumo.txt` com o passo a passo (só marcos, com tempos e fila) e devolve o caminho."""
    nomes = {eid: e.nome for eid, e in ctx.grafo.estruturas.items()}

    def local(eid) -> str:
        if eid is None or pd.isna(eid):
            return "—"
        s = str(eid)
        if s in nomes:
            return nomes[s] or s
        if s in ctx.grafo.nos:
            no = ctx.grafo.nos[s]
            if no.estrutura_id and no.estrutura_id in nomes:
                return f"{nomes[no.estrutura_id] or no.estrutura_id} ({s})"
            if no.referente:
                return f"{no.referente} ({s})"
        if s in ctx.grafo.zonas_criticas:
            zc = ctx.grafo.zonas_criticas[s]
            rio = ctx.grafo.arcos[zc.arcos[0]].rio_ramal if zc.arcos and zc.arcos[0] in ctx.grafo.arcos else None
            return f"Zona Crítica {s} ({rio})" if rio else f"Zona Crítica {s}"
        return s

    df = ctx.log.para_dataframe().sort_values("t", kind="stable").reset_index(drop=True)
    ids = filtro or sorted(df["comboio_id"].unique())
    Path(base).parent.mkdir(parents=True, exist_ok=True)
    caminho = base + "_resumo.txt"

    usados: set[str] = set()
    blocos: list[str] = []
    for cid in ids:
        d = df[df["comboio_id"] == cid]
        if d.empty:
            continue
        linhas = [f"\n{'=' * 110}\nCOMBOIO {cid} ({d['empresa'].iloc[0]})\n{'=' * 110}"]
        chegada: dict[str, float] = {}      # local -> instante em que pediu a estrutura (chegou ao ponto de espera)
        chegada_est: dict[str, float] = {}  # local -> instante de entrada na estrutura (para tempo total até liberar)
        ini_oper: dict[str, float] = {}     # terminal -> início da operação
        ini_ecl: dict[str, float] = {}      # eclusa -> início da eclusagem
        ini_trav: dict[str, float] = {}     # ponte/canal -> início da travessia
        ini_zona: dict[str, float] = {}
        ini_viagem = {}
        nav_s = nav_m = 0.0
        t_nav_ini = None
        int_s = int_m = 0.0
        int_t0 = None
        int_loc = None
        int_fases: list[str] = []

        def _flush_int():
            nonlocal int_s, int_m, int_t0, int_loc, int_fases
            if int_s >= 1.0 and int_loc is not None:
                if int_loc in nomes:
                    usados.add(int_loc)
                fases_txt = "+".join(int_fases)
                linhas.append(f"{fmt_t(int_t0)} | {local(int_loc):<38} |   deslocamento interno ({fases_txt}): "
                              f"{int_m:.0f} m em {fmt_dur(int_s)}")
            int_s = int_m = 0.0
            int_t0 = None
            int_loc = None
            int_fases = []

        def _flush_nav():
            nonlocal nav_s, nav_m, t_nav_ini
            if nav_s > 0:
                linhas.append(f"{fmt_t(t_nav_ini)} | {'Rio / reservatório':<38} | ~ navegação em trecho livre: "
                              f"{nav_m / 1000:.1f} km em {fmt_dur(nav_s)}")
            nav_s = nav_m = 0.0
            t_nav_ini = None

        def _flush_pendentes():
            if int_s > 0 and nav_s > 0 and t_nav_ini is not None and int_t0 is not None and t_nav_ini <= int_t0:
                _flush_nav()
                _flush_int()
            else:
                _flush_int()
                _flush_nav()

        def emitir(t, eid, texto):
            _flush_pendentes()
            if eid in nomes:
                usados.add(eid)
            linhas.append(f"{fmt_t(t)} | {local(eid):<38} | {texto}")

        for r in d.itertuples(index=False):
            r = r._asdict()
            tipo, t, loc = r["tipo"], r["t"], r["local"]
            vid = r.get("viagem_id")
            if tipo == "percurso_arco":
                dur = _num(r.get("duracao_s"))
                ext = _num(r.get("extensao_m"))
                fase = r.get("fase")
                if pd.isna(fase):
                    if int_s > 0:
                        _flush_int()
                    if t_nav_ini is None:
                        t_nav_ini = t - dur
                    nav_s += dur
                    nav_m += ext
                elif fase == "travessia":
                    pass
                else:
                    est_raw = r.get("estrutura_id")
                    eid_int = str(est_raw) if pd.notna(est_raw) else str(loc)
                    if nav_s > 0:
                        _flush_nav()
                    if int_loc is not None and int_loc != eid_int:
                        _flush_int()
                    if int_t0 is None:
                        int_t0 = t - dur
                    int_loc = eid_int
                    int_s += dur
                    int_m += ext
                    if not int_fases or int_fases[-1] != fase:
                        int_fases.append(str(fase))
                continue
            if tipo == "inicio_viagem":
                ini_viagem[vid] = t
                emitir(t, loc, f"INÍCIO DA VIAGEM {vid}: {r.get('produto')} {_num(r.get('tonelagem_alvo_t')):,.0f} t em "
                               f"{_num(r.get('n_barcacas')):.0f} barcaça(s){' [PARCIAL]' if r.get('parcial') else ''}".replace(",", "."))
            elif tipo == "chegada_espera":
                chegada[loc] = t
                chegada_est.setdefault(loc, t)
                emitir(t, loc, f"CHEGOU ao ponto de espera ({r.get('no')}) — motivo: {r.get('motivo')}  → pediu a estrutura")
            elif tipo in ("autorizado", "autorizado_terminal"):
                esp = _num(r.get("espera_fila_s"))
                t_ped = chegada.pop(loc, t - esp)
                chegada_est.setdefault(loc, t_ped)
                o = f"p/ {r.get('operacao')} no berço {r.get('berco')}" if tipo == "autorizado_terminal" else ""
                emitir(t, loc, f"AUTORIZADO {o}".rstrip() +
                       f" | FILA = {fmt_dur(esp)}  (pediu {fmt_t(t_ped)} → autorizado {fmt_t(t)})"
                       + ("  [estava livre]" if esp < 1 else ""))
            elif tipo in ("amarracao_fila", "amarracao_desmembramento"):
                emitir(t, loc, f"amarração no ponto de espera ({r.get('no')}), motivo {r.get('motivo')}: {fmt_dur(_num(r.get('duracao_s')))}")
            elif tipo == "promocao_espera":
                emitir(t, loc, f"promovido na fila: {r.get('de')} → {r.get('para')} (ponto principal liberou)")
            elif tipo == "inicio_reposicionamento":
                emitir(t, loc, f"[câmara vazia reposicionando em paralelo: {r.get('de')} → {r.get('para')}, "
                               f"duração {fmt_dur(_num(r.get('duracao_s')))}]")
            elif tipo == "inicio_operacao_terminal":
                ini_oper[loc] = t
                emitir(t, loc, f"INÍCIO {r.get('operacao')} de {r.get('produto')} ({_num(r.get('n_barcacas')):.0f} barcaças, berço {r.get('berco')})")
            elif tipo == "desamarrar_barcaca":
                emitir(t, loc, f"  barcaça {r.get('barcaca')}: desamarrar {fmt_dur(_num(r.get('duracao_s')))}")
            elif tipo == "destampar_barcaca":
                emitir(t, loc, f"  barcaça {r.get('barcaca')}: destampar {fmt_dur(_num(r.get('duracao_s')))}")
            elif tipo == "operacao_barcaca":
                emitir(t, loc, f"  barcaça {r.get('barcaca')}: {r.get('operacao')} {_num(r.get('tonelagem_t')):,.0f} t "
                               f"a {_num(r.get('vazao_t_h')):.0f} t/h = {fmt_dur(_num(r.get('duracao_s')))}".replace(",", "."))
            elif tipo == "tampar_barcaca":
                emitir(t, loc, f"  barcaça {r.get('barcaca')}: tampar {fmt_dur(_num(r.get('duracao_s')))}")
            elif tipo == "amarrar_comboio_terminal":
                emitir(t, loc, f"  amarrar comboio completo para sair: {fmt_dur(_num(r.get('duracao_s')))}")
            elif tipo == "fim_operacao_terminal":
                dur = t - ini_oper.pop(loc, t)
                emitir(t, loc, f"FIM {r.get('operacao')} — operação durou {fmt_dur(dur)}; comboio com {_num(r.get('tonelagem_comboio_t')):,.0f} t".replace(",", "."))
            elif tipo == "liberou_terminal":
                dur_tot = t - chegada_est.pop(loc, t)
                emitir(t, loc, f"LIBEROU o berço {r.get('berco')} (tempo total no terminal até liberar: {fmt_dur(dur_tot)})")
            elif tipo == "desmembra":
                emitir(t, loc, f"DESMEMBRA em {_num(r.get('grupos')):.0f} grupos ({_num(r.get('passagens')):.0f} passagens)")
            elif tipo == "desmembra_coordenado":
                emitir(t, loc, f"DESMEMBRA COORDENADO: subindo={r.get('u')} ({_num(r.get('grupos_u')):.0f} gr) + "
                               f"descendo={r.get('d')} ({_num(r.get('grupos_d')):.0f} gr) em {_num(r.get('passagens')):.0f} passagens")
            elif tipo == "passagem_inteira":
                pass
            elif tipo == "inicio_eclusagem":
                ini_ecl[loc] = t
                emitir(t, loc, f"INÍCIO eclusagem {r.get('rotulo')} ({r.get('de')} → {r.get('para')}"
                               f"{', retorno vazio' if r.get('retorno_vazio') else ''})")
            elif tipo == "fim_eclusagem":
                emitir(t, loc, f"FIM eclusagem {r.get('rotulo')}: ciclo da câmara {fmt_dur(_num(r.get('duracao_s')))}; "
                               f"total desde a entrada {fmt_dur(t - ini_ecl.pop(loc, t))}")
            elif tipo == "reagrupa":
                emitir(t, loc, "REAGRUPA o comboio (todos os grupos passaram)")
            elif tipo == "liberou_eclusa":
                dur_tot = t - chegada_est.pop(loc, t)
                emitir(t, loc, f"LIBEROU a eclusa (tempo total na estrutura até liberar: {fmt_dur(dur_tot)})")
            elif tipo == "inicio_travessia":
                ini_trav[loc] = t
                emitir(t, loc, f"INÍCIO travessia {r.get('de')} → {r.get('para')}")
            elif tipo == "fim_travessia":
                emitir(t, loc, f"FIM travessia: durou {fmt_dur(t - ini_trav.pop(loc, t))}")
            elif tipo == "liberou_travessia":
                dur_tot = t - chegada_est.pop(loc, t)
                emitir(t, loc, f"LIBEROU a travessia (tempo total na estrutura até liberar: {fmt_dur(dur_tot)})")
            elif tipo == "entrada_zona":
                ini_zona[loc] = t
                emitir(t, loc, "ENTRA na zona crítica")
            elif tipo == "saida_zona":
                emitir(t, loc, f"SAI da zona crítica (permaneceu {fmt_dur(t - ini_zona.pop(loc, t))})")
            elif tipo == "espera_parceiro":
                emitir(t, loc, f"ESPERA parceiro para trocar chatas (janela {fmt_dur(_num(r.get('janela_s')))})")
            elif tipo == "parceiro_nao_veio":
                emitir(t, loc, f"parceiro não chegou na janela — esperou {fmt_dur(_num(r.get('espera_s')))} e segue solo")
            elif tipo == "pareamento":
                emitir(t, loc, f"PAREAMENTO: líder {r.get('lider')} + seguidor {r.get('seguidor')} "
                               f"({_num(r.get('passagens_sem')):.0f} → {_num(r.get('passagens_com_coordenacao')):.0f} passagens)")
            elif tipo == "inicio_volta":
                emitir(t, loc, f"INÍCIO DA VOLTA VAZIA ({vid})")
            elif tipo == "fim_viagem":
                emitir(t, loc, f"FIM DA VIAGEM {vid}: ciclo completo (ida + terminal + volta) = {fmt_dur(t - ini_viagem.get(vid, t))}")
        _flush_pendentes()
        blocos.append("\n".join(linhas))

    cab = [f"PASSO A PASSO (RESUMO) — {titulo}",
           "d00 00:00 = início da simulação. Tempos: h = horas, min = minutos.",
           "FILA = instante em que foi AUTORIZADO − instante em que PEDIU a estrutura (chegada ao ponto de espera).",
           "Estruturas citadas: " + "; ".join(f"{nomes.get(e, e)} = {e}" for e in sorted(usados))]
    Path(caminho).write_text("\n".join(cab) + "\n" + "\n".join(blocos) + "\n", encoding="utf-8")
    return caminho


def main():
    coord = "--sem-coord" not in sys.argv
    filtro = None
    for a in sys.argv:
        if a.startswith("--comboios="):
            filtro = a.split("=", 1)[1].split(",")
    nome = "com_coordenacao" if coord else "sem_coordenacao"

    grafo = carregar_grafo(_gpkg_mais_recente())
    xlsx = "dados/entrada_demanda_2025.xlsx"
    gerar_planilha_cenario_2025(xlsx, grafo, meses=(2,))
    ctx = rodar_entrada(grafo, carregar_entrada(xlsx, grafo), coordenacao=coord)
    print("Gerado:", exportar_passo_a_passo(ctx, f"saidas/passo_a_passo_{nome}", f"fevereiro/2025 — {nome}", filtro))


if __name__ == "__main__":
    main()
