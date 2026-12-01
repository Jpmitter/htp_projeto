"""Testes do processo estocástico: distribuições, chave liga/desliga, teto da Capitania e Monte Carlo."""
import random
import pytest

from htp import (Distribuicao, ErroEntrada, GeometriaEclusa, PerfilEstocastico, Roteador, carregar_entrada,
                 carregar_grafo, comboio_padrao, comparar_ab_replicacoes, criar_planilha_modelo,
                 exportar_replicacoes_xlsx, preencher_distribuicoes_padrao, rodar_cenario, rodar_entrada,
                 rodar_replicacoes)
from tests.test_entrada import editar


@pytest.fixture
def grafo(caminho_gpkg):
    return carregar_grafo(caminho_gpkg)


# ------------------------------------------------------------------------------------------ distribuições puras
def test_distribuicoes_fixo_uniforme_triangular():
    rng = random.Random(42)

    dfixa = Distribuicao.fixa(10.0)
    assert all(dfixa.amostrar(rng) == 10.0 for _ in range(10))

    dunif = Distribuicao("uniforme", 4.0, 5.0, 8.0)
    am_u = [dunif.amostrar(rng) for _ in range(3000)]
    assert min(am_u) >= 4.0 and max(am_u) <= 8.0
    assert sum(am_u) / len(am_u) == pytest.approx(6.0, abs=0.1)

    dtri = Distribuicao("triangular", 8.5, 10.0, 11.0)
    am_t = [dtri.amostrar(rng) for _ in range(4000)]
    assert min(am_t) >= 8.5 and max(am_t) <= 11.0
    assert sum(am_t) / len(am_t) == pytest.approx((8.5 + 10.0 + 11.0) / 3.0, abs=0.08)


# ------------------------------------------------------------------------------------------ chave liga/desliga + Capitania
def test_chave_estocastico_desligada_reproduz_auditoria_deterministica_identica(tmp_path, grafo):
    """Mesmo com distribuições preenchidas, `estocastico_ativo = nao` reproduz exatamente o modo determinístico."""
    arq_det = tmp_path / "det.xlsx"
    arq_off = tmp_path / "est_off.xlsx"
    criar_planilha_modelo(str(arq_det), grafo, incluir_distribuicoes=False)
    criar_planilha_modelo(str(arq_off), grafo, incluir_distribuicoes=True)

    ent_det = carregar_entrada(str(arq_det), grafo)
    ent_off = carregar_entrada(str(arq_off), grafo)
    assert ent_off.parametros.estocastico_ativo is False
    assert "vel_carregado_kmh" not in ent_off.estocastico.parametros
    assert "vel_carregado_nos" in ent_off.estocastico.parametros

    k_det = rodar_entrada(grafo, ent_det).kpis()
    k_off = rodar_entrada(grafo, ent_off).kpis()
    assert k_off["geral"]["tempo_total_s"] == pytest.approx(k_det["geral"]["tempo_total_s"])
    assert k_off["coordenacao"]["total_eclusagens"] == k_det["coordenacao"]["total_eclusagens"]
    assert k_off["terminais"]["EST74"]["tempo_operacao_total_s"] == pytest.approx(
        k_det["terminais"]["EST74"]["tempo_operacao_total_s"]
    )


def test_estocastico_ligado_varia_por_semente_reproduz_e_respeita_teto_normativo(tmp_path, grafo):
    """Com `estocastico_ativo = sim`:
    1. Mesma semente reproduz tempos idênticos; semente diferente varia;
    2. Eclusas, terminais e navegação em rio variam dentro dos limites configurados;
    3. Velocidade sorteada jamais ultrapassa `Velocidade_max_nos` da Capitania nos arcos normativos.
    """
    arq = tmp_path / "est.xlsx"
    criar_planilha_modelo(str(arq), grafo)
    preencher_distribuicoes_padrao(str(arq), ativar=True)

    e1 = carregar_entrada(str(arq), grafo)
    e2 = carregar_entrada(str(arq), grafo)
    e3 = carregar_entrada(str(arq), grafo)
    e3.parametros.semente = 99

    ctx1 = rodar_entrada(grafo, e1)
    ctx2 = rodar_entrada(grafo, e2)
    ctx3 = rodar_entrada(grafo, e3)
    # Também confere que passar `estocastico=False` sobrescreve a planilha ligada para auditar
    ctx_aud = rodar_entrada(grafo, carregar_entrada(str(arq), grafo), estocastico=False)

    assert ctx1.env.now == pytest.approx(ctx2.env.now)
    assert ctx1.env.now != pytest.approx(ctx3.env.now)
    assert ctx1.env.now != pytest.approx(ctx_aud.env.now)

    # Teto normativo da Capitania nos arcos com limite no `.gpkg`
    for ev in ctx1.log.do_tipo("percurso_arco"):
        arco = grafo.arcos[ev.local]
        if arco.vel_max_nos is not None:
            assert ev.detalhes["vel_nos"] <= arco.vel_max_nos + 1e-9

    # Durações de eclusagem (EST22 nominal = 10 + 14 = 24 min = 1440 s) variam dentro da envoltória
    ecls = ctx1.log.do_tipo("fim_eclusagem")
    assert len({round(e.detalhes["duracao_s"], 4) for e in ecls}) > 1
    # Vazão efetiva do terminal (500 * [0.85, 1.10] = [425, 550]) registrada nas operações
    ops = ctx1.log.do_tipo("operacao_barcaca")
    assert all(425.0 - 1e-6 <= o.detalhes["vazao_t_h"] <= 550.0 + 1e-6 for o in ops)


# ------------------------------------------------------------------------------------------ validações da planilha
def test_validacao_erros_distribuicao_na_planilha(tmp_path, grafo):
    arq = tmp_path / "err.xlsx"
    criar_planilha_modelo(str(arq), grafo, incluir_distribuicoes=True)

    editar(arq, "Parametros", "chave", "semente", "distribuicao", "uniforme")
    editar(arq, "Parametros", "chave", "semente", "parametro_1", 1)
    editar(arq, "Parametros", "chave", "semente", "parametro_2", 5)
    editar(arq, "Parametros", "chave", "vel_vazio_nos", "parametro_1", 12.0)   # p1 > p2 (p2=9)
    editar(arq, "Parametros", "chave", "vel_carregado_nos", "valor", 20.0)     # fora de [8.5/1.852, 11.0/1.852]
    editar(arq, "Parametros", "chave", "terminal_tampar_min", "distribuicao", None)  # p1/p2 com dist vazia

    with pytest.raises(ErroEntrada) as exc:
        carregar_entrada(str(arq), grafo)
    msg = str(exc.value)
    assert "não aceita distribuição estocástica" in msg
    assert "maior que 'parametro_2'" in msg
    assert "deve estar entre parametro_1" in msg
    assert "'distribuicao' None" in msg or "distribuicao" in msg


# ------------------------------------------------------------------------------------------ replicações Monte Carlo
def test_rodar_e_comparar_ab_replicacoes_com_ic95_e_xlsx(tmp_path, grafo):
    """Roda 3 replicações rápidas (São Simão -> Pederneiras com 1 comboio, cobrindo terminal + eclusa + ponte + zona)
    e verifica estatísticas, não-mutação de `entrada` e exportação `.xlsx`."""
    arq = tmp_path / "mc.xlsx"
    criar_planilha_modelo(str(arq), grafo, incluir_distribuicoes=True)
    editar(arq, "Parametros", "chave", "estocastico_ativo", "valor", "sim")

    ent = carregar_entrada(str(arq), grafo)
    s_orig = ent.parametros.semente

    rep = rodar_replicacoes(grafo, ent, n_replicacoes=3, semente_inicial=10, coordenacao=False)
    assert rep["n_replicacoes"] == 3
    assert rep["sementes"] == [10, 11, 12]
    assert ent.parametros.semente == s_orig
    st = rep["estatisticas"]["tempo_total_h"]
    assert st["n"] == 3 and st["desvio_padrao"] > 0.0
    assert st["ic95_inf"] < st["media"] < st["ic95_sup"]

    ab = comparar_ab_replicacoes(grafo, ent, n_replicacoes=3, semente_inicial=10)
    assert ab["sementes"] == [10, 11, 12]
    assert len(ab["diferencas_pareadas"]) == 3
    saida_xlsx = tmp_path / "saida_mc.xlsx"
    exportar_replicacoes_xlsx(ab, str(saida_xlsx))
    assert saida_xlsx.exists()


def test_rodar_cenario_suporta_perfil_estocastico(grafo):
    geo = GeometriaEclusa(grafo, "EST22")
    c = comboio_padrao("C1", linhas=1)
    r = Roteador(grafo).rota(geo.pontas["jusante"], geo.pontas["montante"], c)
    perfil = PerfilEstocastico(parametros={"eclusa_fator_enchimento": Distribuicao("uniforme", 0.5, 1.0, 1.5)})

    d1 = rodar_cenario(grafo, [(c, r, 0)], estocastico=False, perfil_estocastico=perfil).env.now
    e1 = rodar_cenario(grafo, [(c, r, 0)], estocastico=True, perfil_estocastico=perfil).env.now
    assert d1 != pytest.approx(e1)


# ------------------------------------------------------------------------------------------ regressões da auditoria (C1, C2, M1, M2, M3)
def test_aquecimento_fecha_intervalos_em_aberto_e_exclui_fila_inicial(tmp_path, grafo):
    """C1 + C2: ocupações que cruzam `aquecimento_s` ou chegam a `until_s` são recortadas a `[t_aq, t_fim]`,
    e pedidos entrados na fila inicial (`t < aquecimento_s`) não contaminam a fila pós-aquecimento."""
    from openpyxl import load_workbook
    from htp import preencher_aba_demanda

    arq = tmp_path / "aq_c12.xlsx"
    criar_planilha_modelo(str(arq), grafo)
    editar(arq, "Parametros", "chave", "partida_escalonada", "valor", "nao")
    wb = load_workbook(str(arq))
    ws_c = wb["Comboios"]
    for row in ws_c.iter_rows(min_row=2, max_row=2):
        row[2].value = 2                                  # 2 comboios LDC partem juntos em t = 0
    wb["Viagens"].delete_rows(2, wb["Viagens"].max_row)
    wb.save(str(arq))
    preencher_aba_demanda(str(arq), [{
        "mes": 2, "origem": "Terminal LDC Sao Simao", "destino": "Terminal LDC Pederneiras",
        "produto": "Soja", "volume_t": 12000.0, "empresa": "LDC", "observacao": "fila inicial t=0",
    }])

    # 2º comboio entra na fila em t=0 e assume o berço em ~12,9h.
    # Com aquecimento=5h e until=15h: fila vinda de t=0 é ignorada e ocupação [5h, 15h] = 10h (100% de utilização).
    ent = carregar_entrada(str(arq), grafo)
    ctx = rodar_entrada(grafo, ent, until_s=15 * 3600.0)
    ctx.params.aquecimento_s = 5 * 3600.0
    k_5 = ctx.kpis()
    t_est74 = k_5["terminais"]["EST74"]
    assert t_est74["espera_fila_total_s"] == pytest.approx(0.0)
    assert t_est74["tempo_berco_ocupado_s"] == pytest.approx(10 * 3600.0)
    assert t_est74["utilizacao_bercos"] == pytest.approx(1.0)

    # Com aquecimento=13h e until=15h: ocupação aberta desde 12,9h (< 13h) recorta exatamente para [13h, 15h] = 2h.
    ctx.params.aquecimento_s = 13 * 3600.0
    k_13 = ctx.kpis()
    assert k_13["terminais"]["EST74"]["tempo_berco_ocupado_s"] == pytest.approx(2 * 3600.0)
    assert k_13["terminais"]["EST74"]["utilizacao_bercos"] == pytest.approx(1.0)


def test_sorteio_velocidade_apenas_em_trecho_livre_e_amarracoes_independentes_no_par(grafo):
    """M1 + M2: manobras internas não consomem sorteio de velocidade; amarrações no par sorteiam independentemente."""
    geo = GeometriaEclusa(grafo, "EST22")
    rot = Roteador(grafo)
    c_u = comboio_padrao("U1", empresa="LDC")
    c_d = comboio_padrao("D1", empresa="LDC")
    r_u = rot.rota(geo.pontas["jusante"], geo.pontas["montante"], c_u)
    r_d = rot.rota(geo.pontas["montante"], geo.pontas["jusante"], c_d)
    perfil = PerfilEstocastico(parametros={
        "vel_carregado_nos": Distribuicao("uniforme", 4.0, 5.4, 7.0),
        "amarracao_espera_s": Distribuicao("uniforme", 60.0, 120.0, 240.0),
    })

    # Teste M2 (amarrações independentes em `executar_par`)
    ctx_par = rodar_cenario(grafo, [(c_u, r_u, 0.0), (c_d, r_d, 0.0)], coordenacao=True,
                            estocastico=True, perfil_estocastico=perfil)
    ams = ctx_par.log.do_tipo("amarracao_desmembramento")
    assert len(ams) >= 4
    assert len({round(e.detalhes["duracao_s"], 4) for e in ams}) > 1

    # Teste M1 (manobras internas de terminal/eclusa ficam na velocidade nominal; trecho livre varia)
    c_nav = comboio_padrao("N1", empresa="LDC")
    r_nav = rot.rota("PT40", "PT12", c_nav)
    ctx_nav = rodar_cenario(grafo, [(c_nav, r_nav, 0.0)], coordenacao=False,
                            estocastico=True, perfil_estocastico=perfil)
    vel_nom_car = ctx_nav.params.vel_carregado_nos
    vel_nom_vaz = ctx_nav.params.vel_vazio_nos
    internos = [e for e in ctx_nav.log.do_tipo("percurso_arco")
                if e.detalhes.get("fase") is not None and e.detalhes.get("limitada_por") == "comboio"]
    assert internos
    assert all(e.detalhes["vel_nos"] == pytest.approx(vel_nom_car)
               or e.detalhes["vel_nos"] == pytest.approx(vel_nom_vaz) for e in internos)
    livres = [e for e in ctx_nav.log.do_tipo("percurso_arco")
              if e.detalhes.get("fase") is None and e.detalhes.get("velocidade_assumida")
              and e.detalhes.get("limitada_por") == "comboio"]
    assert len({round(e.detalhes["vel_nos"], 4) for e in livres}) > 1


def test_planilha_modelo_nao_inclui_parametro_legado_sem_efeito(tmp_path, grafo):
    """M3: `duplo_tiete_chatas_por_linha` não aparece na aba Parametros da planilha."""
    from openpyxl import load_workbook

    arq = tmp_path / "m3.xlsx"
    criar_planilha_modelo(str(arq), grafo, incluir_distribuicoes=True)
    ws = load_workbook(str(arq))["Parametros"]
    chaves = {r[0] for r in ws.iter_rows(min_row=2, values_only=True) if r[0]}
    assert "duplo_tiete_linhas" in chaves
    assert "duplo_tiete_chatas_por_linha" not in chaves


def test_monte_carlo_registra_todas_as_secoes_de_kpis_e_metadados(tmp_path, grafo):
    """Garante que o Monte Carlo registra metadados, todas as seções (estruturas, terminais, zonas,
    empresas, comboios), deltas por estrutura, regime pós-aquecimento e exporta todas as abas."""
    from openpyxl import load_workbook

    arq = tmp_path / "mc_full.xlsx"
    criar_planilha_modelo(str(arq), grafo, incluir_distribuicoes=True)
    editar(arq, "Parametros", "chave", "estocastico_ativo", "valor", "sim")
    ent = carregar_entrada(str(arq), grafo)

    ab = comparar_ab_replicacoes(grafo, ent, n_replicacoes=2, semente_inicial=5, aquecimento_extra_s=3600.0)
    assert ab["metadados"]["n_replicacoes"] == 2
    assert ab["metadados"]["semente_inicial"] == 5

    sec = ab["com_coordenacao"]["secoes_mc"]
    assert sec["estruturas"] and "nome" in sec["estruturas"][0] and "tipo" in sec["estruturas"][0]
    assert sec["terminais"] and "nome" in sec["terminais"][0] and "utilizacao_bercos_media" in sec["terminais"][0]
    assert sec["zonas_criticas"] and sec["empresas"] and sec["comboios"]
    assert ab["delta_estruturas"]
    assert "pos_aquecimento" in ab["com_coordenacao"]
    assert ab["com_coordenacao"]["pos_aquecimento"]["terminais"]

    xlsx_out = tmp_path / "mc_todos_kpis.xlsx"
    exportar_replicacoes_xlsx(ab, str(xlsx_out))
    abas = set(load_workbook(str(xlsx_out)).sheetnames)
    esperadas = {
        "metadados", "estatisticas_sem", "estatisticas_com", "estatisticas_delta",
        "estruturas_sem", "estruturas_com", "delta_estruturas",
        "terminais_sem", "terminais_com", "zonas_sem", "zonas_com",
        "empresas_sem", "empresas_com", "comboios_sem", "comboios_com",
        "regime_geral_com", "regime_terminais_com", "regime_estruturas_com",
    }
    assert esperadas <= abas


def test_consolidacao_e_exportacao_sensibilidade_vazao(tmp_path, grafo):
    """Garante que o consolidado de sensibilidade simétrica da vazão (SEM vs COM) gera todas as abas e 4 PNGs."""
    from openpyxl import load_workbook
    from experimento_sensibilidade_vazao import (
        consolidar_resultados_sensibilidade,
        exportar_sensibilidade_xlsx,
        gerar_graficos_png,
    )

    arq = tmp_path / "sens_in.xlsx"
    criar_planilha_modelo(str(arq), grafo, incluir_distribuicoes=True)
    editar(arq, "Parametros", "chave", "estocastico_ativo", "valor", "sim")

    resultados = {}
    for v in (400.0, 1000.0):
        ent = carregar_entrada(str(arq), grafo)
        for cfg in ent.terminais.values():
            cfg.vazao_t_h = v
        resultados[v] = comparar_ab_replicacoes(grafo, ent, n_replicacoes=2, semente_inicial=1)

    dfs = consolidar_resultados_sensibilidade(resultados, ano_todo=False, n_replicacoes=2, estocastico=True)
    assert list(dfs["resumo_comparativo"]["vazao_t_h"]) == [400.0, 1000.0]
    assert len(dfs["tabela_tcc_formatada"]) == 4  # 2 vazões x (Sem coordenação + Com coordenação)
    # Com maior vazão, o ciclo médio em 1000 t/h deve ser menor que em 400 t/h
    c_400, c_1000 = dfs["resumo_comparativo"]["ciclo_medio_h_com_media"].tolist()
    assert c_1000 < c_400

    xlsx_out = tmp_path / "sens_out.xlsx"
    exportar_sensibilidade_xlsx(dfs, str(xlsx_out))
    abas = set(load_workbook(str(xlsx_out)).sheetnames)
    assert {"resumo_comparativo", "tabela_tcc_formatada", "ganhos_coordenacao_tcc", "graficos_excel"} <= abas

    pngs = gerar_graficos_png(dfs["resumo_comparativo"], str(tmp_path / "figs"), ano_todo=False)
    assert len(pngs) == 4 and all((tmp_path / "figs" / p.split("\\")[-1].split("/")[-1]).is_file() for p in pngs)
