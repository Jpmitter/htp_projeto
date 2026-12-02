"""Cenário Base 2025 (Demanda Mensal em Fluxo Contínuo): operação LDC nos terminais de São Simão e Pederneiras.

Em 2025 apenas a LDC operou terminais de granéis (Terminal LDC Sao Simao -> Terminal LDC Pederneiras),
utilizando seus 6 comboios próprios (33.360 t) mais os 11 comboios contratados de armadores
(8 TNPM_PBV + 3 EGTM), totalizando 17 comboios 2x2 (101.760 t) em pool compartilhado:
- LDC      (6 comboios, 33.360 t): 4x (4x1.500 t) + 2x (4x1.170 t)
- TNPM_PBV (8 comboios, 48.864 t): 5x (4x1.500 t) + 1x (1.500+3x1.628 t) + 2x (4x1.560 t)
- EGTM     (3 comboios, 19.536 t): 3x (4x1.628 t)

Uso:
    python exemplo_demanda_2025.py              # roda fevereiro/2025 (rápido) com comparação A/B
    python exemplo_demanda_2025.py --ano-todo   # roda fev–dez/2025 completo (2,04 Mt) com comparação A/B
    python exemplo_demanda_2025.py --ano-todo --replicacoes=10   # Monte Carlo completo
    python exemplo_demanda_2025.py --escalonar                   # liga o escalonamento inicial em t=0 (padrão: nao)
"""
import re
import sys
from pathlib import Path

from openpyxl import load_workbook

from htp import (carregar_entrada, carregar_grafo, comparar_ab, comparar_ab_replicacoes, criar_planilha_modelo,
                 exportar_pacote_padronizado, exportar_replicacoes_xlsx, ler_demanda_hidrovia_xlsx,
                 preencher_aba_demanda, preencher_distribuicoes_padrao, rodar_entrada)
from htp.frota_padrao import (CALADO_CARREGADA_PADRAO_M, CHATA_BOCA_M, CHATA_CALADO_VAZIA_M, CHATA_COMP_M,
                              EMPURRADOR_BOCA_M, EMPURRADOR_CALADO_M, EMPURRADOR_COMP_M)


def _gpkg_mais_recente(pasta="dados") -> str:
    achados = sorted(Path(pasta).glob("Hidrovia_Tiete_Parana_preenchido_v*.gpkg"),
                     key=lambda p: int(re.search(r"_v(\d+)\.gpkg$", p.name).group(1)))
    return str(achados[-1])


def gerar_planilha_cenario_2025(
    caminho_xlsx: str,
    grafo,
    meses: tuple[int, ...] | None = None,
    modo_despacho: str = "diario",
    partida_escalonada: bool = False,
    janela_coordenacao_min: float = 30.0,
) -> None:
    """Cria a planilha completa do cenário base 2025 com as 3 empresas (17 comboios) e a aba Demanda preenchida."""
    criar_planilha_modelo(caminho_xlsx, grafo)
    wb = load_workbook(caminho_xlsx)

    # 0. Define os parâmetros operacionais padrão do Cenário Base 2025 (`diario`, sem escalonar, sem warm-up, W=30 min)
    ws_p = wb["Parametros"]
    ajustes = {
        "modo_despacho": modo_despacho,
        "partida_escalonada": "sim" if partida_escalonada else "nao",
        "aquecimento_dias": 0,
        "janela_coordenacao_min": janela_coordenacao_min,
    }
    for row in ws_p.iter_rows(min_row=2):
        chave = row[0].value
        if chave in ajustes:
            row[1].value = ajustes[chave]

    # 1. Modelos físicos em Embarcacoes (todas as capacidades reais da tabela)
    ws_e = wb["Embarcacoes"]
    ws_e.delete_rows(2, ws_e.max_row)
    ws_e.append(["empurrador", "EMP_PADRAO", EMPURRADOR_COMP_M, EMPURRADOR_BOCA_M, EMPURRADOR_CALADO_M,
                 None, None, None, None, "empurrador padrão (~920 HP)"])
    for mid, cap, obs in [
        ("CHATA_1500", 1500.0, "LDC / TNPM / EGTM"),
        ("CHATA_1170", 1170.0, "LDC (barcaça 1.170 t)"),
        ("CHATA_1628", 1628.0, "TNPM / EGTM (barcaça 1.628 t)"),
        ("CHATA_1560", 1560.0, "PBV (média 23.396 t / 15 barcaças)"),
    ]:
        ws_e.append(["chata", mid, CHATA_COMP_M, CHATA_BOCA_M, CALADO_CARREGADA_PADRAO_M,
                     CHATA_CALADO_VAZIA_M, cap, None, None, obs])

    # 2. Frota de 17 comboios (3 empresas: LDC, TNPM_PBV, EGTM)
    ws_c = wb["Comboios"]
    ws_c.delete_rows(2, ws_c.max_row)
    ws_c.append(["LDC_A", "LDC", 4, "EMP_PADRAO", "CHATA_1500;CHATA_1500", "CHATA_1500;CHATA_1500", None, None])
    ws_c.append(["LDC_B", "LDC", 2, "EMP_PADRAO", "CHATA_1170;CHATA_1170", "CHATA_1170;CHATA_1170", None, None])
    ws_c.append(["TNPM", "TNPM_PBV", 5, "EMP_PADRAO", "CHATA_1500;CHATA_1500", "CHATA_1500;CHATA_1500", None, None])
    ws_c.append(["TNPM_M", "TNPM_PBV", 1, "EMP_PADRAO", "CHATA_1500;CHATA_1628", "CHATA_1628;CHATA_1628", None, None])
    ws_c.append(["PBV", "TNPM_PBV", 2, "EMP_PADRAO", "CHATA_1560;CHATA_1560", "CHATA_1560;CHATA_1560", None, None])
    ws_c.append(["EGTM", "EGTM", 3, "EMP_PADRAO", "CHATA_1628;CHATA_1628", "CHATA_1628;CHATA_1628", None, None])

    # Limpa aba Viagens do modelo mínimo (neste cenário a aba Demanda comanda o despacho contínuo)
    ws_v = wb["Viagens"]
    ws_v.delete_rows(2, ws_v.max_row)
    wb.save(caminho_xlsx)

    # 3. Demanda real de 2025 (Soja + Milho, 2,04 Mt) nos terminais da LDC (pool compartilhado: 6 LDC + 11 contratados)
    dados = ler_demanda_hidrovia_xlsx("Demanda/CARGA-HIDROVIA-TIETE-2025-jan-dez.xlsx")
    if meses is not None:
        dados = [x for x in dados if x[0] in meses]
    linhas = [{
        "mes": mes,
        "origem": "Terminal LDC Sao Simao",
        "destino": "Terminal LDC Pederneiras",
        "produto": prod,
        "volume_t": vol,
        "empresa": None,
        "observacao": "operação 2025 nos terminais LDC (frota própria + contratados)",
    } for mes, prod, vol in dados]
    preencher_aba_demanda(caminho_xlsx, linhas)
    preencher_distribuicoes_padrao(caminho_xlsx)


def _imprimir_relatorio_mc(ab: dict, ano_todo: bool, arq_saida: str) -> None:
    meta = ab["metadados"]
    es0, es1 = ab["sem_coordenacao"]["estatisticas"], ab["com_coordenacao"]["estatisticas"]
    rot = "FEV–DEZ 2025 (ANO COMPLETO)" if ano_todo else "FEVEREIRO 2025"
    cal_dias = 334 if ano_todo else 28
    print(f"\n=== VALIDAÇÃO MONTE CARLO — {rot} (N={ab['n_replicacoes']} replicações) ===")
    print(f"1. Replicabilidade: sementes=[{meta['sementes']}] | frota={meta['n_comboios_frota']} comboios | "
          f"horizonte calendário={cal_dias} dias")
    print(f"   Horizonte concluído (SEM vs COM): {es0['tempo_total_dias']['media']:.2f} ± "
          f"{es0['tempo_total_dias']['ic95_meia_largura']:.2f} d  vs  "
          f"{es1['tempo_total_dias']['media']:.2f} ± {es1['tempo_total_dias']['ic95_meia_largura']:.2f} d")

    print("\n2. Atendimento da demanda e frota (média ± IC 95%):")
    print(f"   Volume entregue COM: {es1['volume_entregue_t']['media']:,.0f} / "
          f"{es1['volume_planejado_t']['media']:,.0f} t ({es1['pct_entregue']['media']:.1%}) | "
          f"viagens={es1['viagens_cheias']['media']:.1f} cheias + {es1['viagens_parciais']['media']:.1f} parciais | "
          f"ciclo={es1['tempo_ciclo_medio_h']['media']:.1f} ± {es1['tempo_ciclo_medio_h']['ic95_meia_largura']:.1f} h")
    for e in ab["com_coordenacao"]["secoes_mc"]["empresas"]:
        print(f"   - {e['empresa']:<9}: {e['entregue_t_media']:,.0f} t | {e['n_viagens_media']:.1f} viagens | "
              f"ciclo={e['tempo_ciclo_medio_h_media']:.1f} ± {e['tempo_ciclo_medio_h_ic95']:.1f} h")

    print("\n3. Eclusas (SEM vs COM coordenação — média ± IC 95%):")
    e_sem = {r["estrutura_id"]: r for r in ab["sem_coordenacao"]["secoes_mc"]["estruturas"] if r["tipo"] == "eclusa"}
    e_com = {r["estrutura_id"]: r for r in ab["com_coordenacao"]["secoes_mc"]["estruturas"] if r["tipo"] == "eclusa"}
    for eid in ("EST22", "EST28", "EST33", "EST36"):
        if eid in e_com:
            a, b = e_sem[eid], e_com[eid]
            print(f"   - {b['nome']:<27} | util: {a['utilizacao_media']:.1%}->{b['utilizacao_media']:.1%} | "
                  f"ecl: {a['eclusagens_media']:.1f}->{b['eclusagens_media']:.1f} | "
                  f"fila tot: {a['espera_fila_total_h_media']:.1f}->{b['espera_fila_total_h_media']:.1f} h")

    print("\n4. Terminais (anual completo vs regime pós-aquecimento de 14 dias — COM coordenação):")
    aq_terms = {r["estrutura_id"]: r for r in (ab["com_coordenacao"].get("pos_aquecimento") or {}).get("terminais", [])}
    for r in ab["com_coordenacao"]["secoes_mc"]["terminais"]:
        eid = r["estrutura_id"]
        extra = ""
        if eid in aq_terms:
            q = aq_terms[eid]
            extra = (f" | pós-aq: util={q['utilizacao_bercos_media']:.1%}, "
                     f"fila med={q['espera_fila_media_h_media']:.2f} h")
        print(f"   - {r['nome']:<38} | util={r['utilizacao_bercos_media']:.1%} | "
              f"fila med={r['espera_fila_media_h_media']:.2f} h | ton={r['tonelagem_movimentada_t_media']:,.0f} t{extra}")

    d = ab["estatisticas_delta"]
    print("\n5. Ganho pareado COM coordenação (SEM - COM, média ± IC 95%):")
    for m, lbl in (("eclusagens_economizadas", "Eclusagens economizadas"),
                   ("travessias_economizadas", "Travessias economizadas"),
                   ("n_pareamentos", "Pareamentos realizados"),
                   ("fila_eclusas_economizada_h", "Fila em eclusas reduzida (h)"),
                   ("fila_estruturas_economizada_h", "Fila em estruturas reduzida (h)"),
                   ("tempo_total_economizado_h", "Tempo total economizado (h)")):
        s = d[m]
        print(f"   - {lbl:<32}: {s['media']:7.2f} ± {s['ic95_meia_largura']:5.2f} "
              f"[min={s['minimo']:.2f}, max={s['maximo']:.2f}]")
    print(f"\nPlanilha completa exportada: {arq_saida}")


if __name__ == "__main__":
    ano_todo = "--ano-todo" in sys.argv
    estocastico = "--estocastico" in sys.argv
    n_rep = next((int(a.split("=", 1)[1]) for a in sys.argv if a.startswith("--replicacoes=")), 0)
    pasta_saida = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--pasta-saida=")), "saidas")
    modo_cli = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--modo-despacho=")), "diario")
    gpkg = _gpkg_mais_recente()
    grafo = carregar_grafo(gpkg)
    xlsx = "dados/entrada_demanda_2025.xlsx"
    meses = None if ano_todo else (2,)
    gerar_planilha_cenario_2025(xlsx, grafo, meses=meses, modo_despacho=modo_cli)

    ent_sem = carregar_entrada(xlsx, grafo)
    ent_com = carregar_entrada(xlsx, grafo)
    if "--escalonar" in sys.argv:
        ent_sem.parametros.partida_escalonada = ent_com.parametros.partida_escalonada = True
    elif "--sem-escalonar" in sys.argv:
        ent_sem.parametros.partida_escalonada = ent_com.parametros.partida_escalonada = False
    for a in sys.argv:   # --aquecimento-dias=N descarta os N primeiros dias dos KPIs (fila inicial de partida simultânea)
        if a.startswith("--aquecimento-dias="):
            ent_sem.parametros.aquecimento_s = ent_com.parametros.aquecimento_s = float(a.split("=")[1]) * 86400.0
    if n_rep > 0:
        ab_mc = comparar_ab_replicacoes(grafo, ent_sem, n_replicacoes=n_rep, estocastico=True,
                                        aquecimento_extra_s=None, progresso=True)
        nome_mc = "validacao_2025_monte_carlo.xlsx" if ano_todo else "fev_2025_monte_carlo.xlsx"
        arq_saida = str(Path(pasta_saida) / nome_mc)
        exportar_replicacoes_xlsx(ab_mc, arq_saida)
        _imprimir_relatorio_mc(ab_mc, ano_todo, arq_saida)
        sys.exit(0)
    ctx_sem = rodar_entrada(grafo, ent_sem, coordenacao=False, estocastico=estocastico)
    ctx_com = rodar_entrada(grafo, ent_com, coordenacao=True, estocastico=estocastico)
    ab = comparar_ab(ctx_sem, ctx_com)

    suf = "2025" if ano_todo else "fev_2025"
    pac_sem = exportar_pacote_padronizado(ab["sem_coordenacao"], pasta_saida, prefixo=f"sem_coord_{suf}_")
    pac_com = exportar_pacote_padronizado(ab["com_coordenacao"], pasta_saida, prefixo=f"com_coord_{suf}_")

    rotulo = "FEV–DEZ 2025 (ANO COMPLETO)" if ano_todo else "FEVEREIRO 2025 (AMOSTRA RÁPIDA)"
    print(f"=== CENÁRIO BASE {rotulo} — 17 COMBOIOS (LDC, TNPM_PBV, EGTM) ===")
    for nome, chave in (("SEM coordenação", "sem_coordenacao"), ("COM coordenação", "com_coordenacao")):
        k = ab[chave]
        dem = k["demanda"]
        g = k["geral"]
        print(f"\n  {nome}:")
        print(f"    Horizonte concluído:  {g['tempo_total_h']/24:.1f} dias")
        print(f"    Volume entregue:      {dem['volume_entregue_t']:,.0f} / {dem['volume_planejado_t']:,.0f} t ({dem['pct_entregue']:.1%})")
        print(f"    Viagens:              {dem['viagens_cheias']} cheias + {dem['viagens_parciais']} parciais")
        print(f"    Vel. comercial (km/h): trânsito={g['vel_comercial_transito_media_kmh']:.2f} | "
              f"ciclo livre={g['vel_comercial_ciclo_livre_media_kmh']:.2f} | efetiva={g['vel_comercial_efetiva_media_kmh']:.2f}")
        print(f"    Eclusagens / vazias:  {k['coordenacao']['total_eclusagens']} / {k['coordenacao']['total_eclusagens_vazias']}")
        print(f"    Pareamentos:          {k['coordenacao']['n_pareamentos']} (economizou {k['coordenacao']['passagens_economizadas']} passagens; "
              f"espera parceiro={k['coordenacao']['espera_parceiro_total_h']:.2f} h)")

    d = ab["delta"]
    print(f"\nEconomia A/B: {d['eclusagens_economizadas']} eclusagens, {d['travessias_economizadas']} travessias, "
          f"fila reduzida em {d['fila_estruturas_economizada_s']/3600:.1f} h, "
          f"tempo total economizado {d['tempo_economizado_min']/60:.1f} h ({d['tempo_economizado_pct']:.1%}).")
    print(f"Tabelas padronizadas exportadas em: {pasta_saida} ({pac_com['xlsx']} + {len(pac_com['csvs'])} CSVs por modo)")
