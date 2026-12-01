"""Planilha de entrada: gerar o modelo, ler, validar (incluindo modelos+lotes) e usar na simulação."""
import pytest
from openpyxl import load_workbook

from htp import (ErroEntrada, GeometriaEclusa, Parametros, Roteador, carregar_entrada, config_eclusas_padrao,
                 config_terminais_padrao, criar_contexto, criar_planilha_modelo, executar_rota)


@pytest.fixture
def grafo(caminho_gpkg):
    from htp import carregar_grafo
    return carregar_grafo(caminho_gpkg)


@pytest.fixture
def planilha(tmp_path, grafo):
    caminho = tmp_path / "entrada.xlsx"
    criar_planilha_modelo(str(caminho), grafo)
    return caminho


def editar(caminho, aba, chave_col, chave, col, valor):
    wb = load_workbook(caminho)
    ws = wb[aba]
    cab = [c.value for c in ws[1]]
    for row in ws.iter_rows(min_row=2):
        if row[cab.index(chave_col)].value == chave:
            row[cab.index(col)].value = valor
            break
    else:
        raise KeyError(chave)
    wb.save(caminho)


def test_modelo_e_lido_de_volta(planilha, grafo):
    wb = load_workbook(planilha)
    # Aba Terminais sem colunas redundantes do gpkg (`n_bercos`, `estado`, `tipo_terminal`)
    cab_term = [c.value for c in wb["Terminais"][1]]
    assert cab_term == ["estrutura_id", "nome", "vazao_t_h", "observacao"]
    # Aba Comboios usa `coluna_1..coluna_4` e `prefixo`/`quantidade`
    cab_comb = [c.value for c in wb["Comboios"][1]]
    assert cab_comb == ["prefixo", "empresa", "quantidade", "empurrador_modelo",
                        "coluna_1", "coluna_2", "coluna_3", "coluna_4"]

    e = carregar_entrada(str(planilha), grafo)
    assert e.parametros == Parametros()                         # valores iniciais = padrões do código
    assert e.eclusas == config_eclusas_padrao(grafo)
    assert e.terminais == config_terminais_padrao(grafo)
    assert e.sentido_rios["Rio Piracicaba"] == "subindo"
    # `carregar_entrada` NÃO muta o grafo original
    assert grafo.sentido_rios == {} and grafo.limites_omissos == {}

    c = e.comboios["LDC1"]
    assert c.empresa == "LDC" and c.empurrador.id == "LDC_E1"
    assert [ch.id for ch in c.chatas()] == ["LDC1.1", "LDC1.2", "LDC1.3", "LDC1.4"]
    d = c.dimensoes()
    assert (round(d.comp_m, 2), round(d.boca_m, 2), d.calado_m) == (137.38, 21.34, 2.7)
    assert c.capacidade_t == 6000.0
    assert c.empurrador.boca_m == 8.5 and c.empurrador.calado_m == 2.2
    v = e.viagens[0]
    assert (v.comboio_id, v.origem, v.destino, v.partida_s, v.carregado, v.volta) == ("LDC1", "PT40", "PT12", 0.0, True, False)
    assert set(e.eclusas) == {"EST08", "EST22", "EST28", "EST33", "EST36", "EST45", "EST49", "EST76"}


def test_lotes_multiplas_empresas_e_instancias_independentes(planilha, grafo):
    """Cadastra 17 comboios de 4 empresas diferentes (LDC, ADM, NR, CA) com apenas 4 linhas na aba Comboios."""
    wb = load_workbook(planilha)
    ws = wb["Comboios"]
    ws.delete_rows(2, ws.max_row)
    ws.append(["LDC", "LDC", 7, "EMP_PADRAO", "CHATA_TIETE;CHATA_TIETE", "CHATA_TIETE;CHATA_TIETE", None, None])
    ws.append(["ADM", "ADM", 5, "EMP_PADRAO", "CHATA_TIETE;CHATA_TIETE", "CHATA_TIETE;CHATA_TIETE", None, None])
    ws.append(["NR", "Nova Roseira", 2, "EMP_PADRAO", "CHATA_TIETE;CHATA_TIETE", "CHATA_TIETE;CHATA_TIETE", None, None])
    ws.append(["CA", "Caramuru Alimentos", 3, "EMP_PADRAO", "CHATA_TIETE;CHATA_TIETE", "CHATA_TIETE;CHATA_TIETE", None, None])
    wb.save(planilha)

    e = carregar_entrada(str(planilha), grafo)
    assert len(e.comboios) == 17
    assert len(e.empurradores) == 17
    assert len(e.chatas) == 68
    assert e.comboios["ADM3"].empresa == "ADM"
    assert e.comboios["ADM3"].empurrador.id == "ADM_E3"
    assert [c.id for c in e.comboios["ADM3"].chatas()] == ["ADM3.1", "ADM3.2", "ADM3.3", "ADM3.4"]
    assert e.comboios["NR2"].empresa == "Nova Roseira"
    assert e.comboios["CA1"].empresa == "Caramuru Alimentos"

    # Cada comboio possui instâncias independentes de chatas (alterar LDC1 não afeta LDC2)
    e.comboios["LDC1"].esvaziar()
    assert e.comboios["LDC1"].tonelagem_t == 0.0
    assert e.comboios["LDC2"].tonelagem_t == 6000.0


def test_valores_digitados_valem_na_simulacao(planilha, grafo):
    wb = load_workbook(planilha)
    assert "Eclusas" not in wb.sheetnames                     # tempos de enchimento vêm do gpkg v11
    assert "Trechos_Omissos" in wb.sheetnames
    editar(planilha, "Parametros", "chave", "amarracao_espera_min", "valor", 3)
    editar(planilha, "Parametros", "chave", "eclusa_portao_montante_min", "valor", 4)
    e = carregar_entrada(str(planilha), grafo)
    assert e.parametros.amarracao_espera_s == 180 and e.parametros.eclusa_portao_montante_s == 240
    g = e.aplicar_no_grafo(grafo)
    ctx = criar_contexto(g, e.parametros, config_eclusas=e.eclusas)
    assert ctx.eclusa("EST22").ciclo_s == 10 * 60 + (240 + 300 + 120 + 120)    # 10 min do gpkg v11
    # e a simulação usa estes números de ponta a ponta (desmembramento: 4 amarrações de 3 min)
    c = e.comboios["LDC1"]
    geo = GeometriaEclusa(g, "EST22")
    rota = Roteador(g).rota(geo.pontas["jusante"], geo.pontas["montante"], c)
    ctx.env.process(executar_rota(ctx.env, c, rota, ctx))
    ctx.env.run()
    am = ctx.log.do_tipo("amarracao_desmembramento")
    assert sum(a.detalhes["duracao_s"] for a in am) == 4 * 180


def test_trechos_omissos_vazio_nao_bloqueia_e_preenchido_restringe_sem_mutar_grafo(planilha, grafo):
    from htp import SemRota, comboio_padrao
    e0 = carregar_entrada(str(planilha), grafo)
    g0 = e0.aplicar_no_grafo(grafo)
    # R081 (TR_PPSJ11_PEEnM6) está vazio em Trechos_Omissos => NÃO bloqueia passagem
    a = grafo.arcos["TR_PPSJ11_PEEnM6"]
    assert Roteador(g0).rota(a.pmi, a.pjf, comboio_padrao("C1")).nos == [a.pmi, a.pjf]
    # Preenchendo calado_max_m = 2.0 na planilha => bloqueia no grafo aplicado, mas preserva o `grafo` original
    editar(planilha, "Trechos_Omissos", "arco", "TR_PPSJ11_PEEnM6", "comp_max_m", 138.5)
    editar(planilha, "Trechos_Omissos", "arco", "TR_PPSJ11_PEEnM6", "boca_max_m", 22.0)
    editar(planilha, "Trechos_Omissos", "arco", "TR_PPSJ11_PEEnM6", "calado_max_m", 2.0)
    e1 = carregar_entrada(str(planilha), grafo)
    g1 = e1.aplicar_no_grafo(grafo)
    assert grafo.limites_omissos == {}                         # grafo original intacto!
    with pytest.raises(SemRota) as err:
        Roteador(g1).rota(a.pmi, a.pjf, comboio_padrao("C1"))
    assert any("calado" in m for _, m in err.value.bloqueios)
    assert Roteador(grafo).rota(a.pmi, a.pjf, comboio_padrao("C1")).nos == [a.pmi, a.pjf]


def test_velocidade_do_comboio_vem_da_planilha(planilha, grafo):
    editar(planilha, "Parametros", "chave", "vel_carregado_kmh", "valor", 12)
    e = carregar_entrada(str(planilha), grafo)
    assert e.parametros.vel_carregado_nos == pytest.approx(12 / 1.852)


def test_terminal_aceita_acento_e_caixa(planilha, grafo):
    editar(planilha, "Viagens", "viagem_id", "V1", "origem", "terminal LDC são simão")
    editar(planilha, "Viagens", "viagem_id", "V1", "destino", "PT44")                          # ou o código do nó
    e = carregar_entrada(str(planilha), grafo)
    assert e.viagens[0].origem == "PT40" and e.viagens[0].destino == "PT44"


def test_erros_listam_aba_e_linha(planilha, grafo):
    editar(planilha, "Terminais", "estrutura_id", "EST74", "vazao_t_h", -10)
    editar(planilha, "Comboios", "prefixo", "LDC", "coluna_2", "CHATA_TIETE;MODELO_INEXISTENTE")
    editar(planilha, "Viagens", "viagem_id", "V1", "origem", "Terminal Inexistente")
    editar(planilha, "Parametros", "chave", "vel_vazio_nos", "valor", "rapido")
    with pytest.raises(ErroEntrada) as e:
        carregar_entrada(str(planilha), grafo)
    msg = str(e.value)
    assert "aba Terminais" in msg and "vazao_t_h" in msg
    assert "MODELO_INEXISTENTE" in msg and "aba Comboios" in msg
    assert "Terminal Inexistente" in msg and "aba Viagens" in msg
    assert "vel_vazio_nos" not in msg or "não é número" in msg


def test_terminal_faltando_e_chave_faltando(planilha, grafo):
    wb = load_workbook(planilha)
    ws = wb["Terminais"]
    for row in list(ws.iter_rows(min_row=2)):
        if row[0].value == "EST74":
            ws.delete_rows(row[0].row)
    ws = wb["Parametros"]
    for row in list(ws.iter_rows(min_row=2)):
        if row[0].value == "semente":
            ws.delete_rows(row[0].row)
    wb.save(planilha)
    with pytest.warns(UserWarning, match="falta a chave 'semente'"):
        with pytest.raises(ErroEntrada) as e:
            carregar_entrada(str(planilha), grafo)
    assert "EST74" in str(e.value)                              # terminal operante sem vazão: erro


def test_prefixo_repetido_em_comboios_da_erro(planilha, grafo):
    wb = load_workbook(planilha)
    wb["Comboios"].append(["LDC", "LDC", 2, "EMP_PADRAO", "CHATA_TIETE;CHATA_TIETE", None, None, None])
    wb.save(planilha)
    with pytest.raises(ErroEntrada, match="comboio repetido 'LDC1'"):
        carregar_entrada(str(planilha), grafo)


def test_distribuicao_invalida_da_erro(planilha, grafo):
    editar(planilha, "Parametros", "chave", "vel_vazio_nos", "distribuicao", "normal")
    with pytest.raises(ErroEntrada, match="aba Parametros.*triangular ou uniforme"):
        carregar_entrada(str(planilha), grafo)
