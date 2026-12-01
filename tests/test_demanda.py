"""Testes da etapa de Demanda mensal em fluxo contínuo, viagens parciais e importador 2025."""
from pathlib import Path
import pytest
from openpyxl import load_workbook

from htp import (ErroEntrada, Parametros, carregar_entrada, carregar_grafo, comboio_padrao, criar_planilha_modelo,
                 distribuir_carga, ler_demanda_hidrovia_xlsx, montar_linhas_demanda_por_tonelagem,
                 preencher_aba_demanda, rodar_entrada)


# ------------------------------------------------------------------------------------------ viagens parciais (subcomboio)
def test_subcomboio_para_carga_monta_formacao_minima_e_distribui_tonelagem():
    """1.500 t -> 1 barcaça (1x1); 2.000 t -> 2 barcaças (1x2, boca 10,67 m); 3.500 t -> 3 barcaças (2+1); 6.000 t -> 4 (2x2)."""
    c = comboio_padrao("LDC1", empresa="LDC")                 # 4 x 1.500 t = 6.000 t

    s1, q1 = c.subcomboio_para_carga(1500.0)
    assert len(s1.chatas()) == 1 and len(s1.linhas) == 1
    assert s1.dimensoes().boca_m == pytest.approx(10.67)
    assert sum(q1) == pytest.approx(1500.0)

    s2, q2 = c.subcomboio_para_carga(2000.0)
    assert len(s2.chatas()) == 2 and len(s2.linhas) == 1      # 1 coluna x 2 barcaças (1x2): passa inteiro nas eclusas!
    assert s2.dimensoes().boca_m == pytest.approx(10.67)
    assert q2 == pytest.approx([1000.0, 1000.0])

    s3, q3 = c.subcomboio_para_carga(3500.0)
    assert len(s3.chatas()) == 3 and len(s3.linhas) == 2      # 2 + 1 (2 colunas)
    assert sum(q3) == pytest.approx(3500.0)

    s4, q4 = c.subcomboio_para_carga(6000.0)
    assert s4 is c and len(s4.chatas()) == 4 and sum(q4) == pytest.approx(6000.0)


def test_distribuir_carga_com_chatas_de_capacidades_diferentes():
    c = comboio_padrao("T1", empresa="TNPM_PBV")
    chatas = c.chatas()
    chatas[0].capacidade_t = 1500.0
    chatas[1].capacidade_t = 1628.0
    chatas[2].capacidade_t = 1628.0
    chatas[3].capacidade_t = 1628.0
    # 3.100 t em 2 barcaças (seleciona as 2 maiores: 1628 + 1628 = 3256 t >= 3100 t)
    sub, cargas = c.subcomboio_para_carga(3100.0)
    assert len(sub.chatas()) == 2
    assert sum(cargas) == pytest.approx(3100.0)
    assert all(q <= ch.capacidade_t + 1e-9 for q, ch in zip(cargas, sub.chatas()))


# ------------------------------------------------------------------------------------------ ciclos e viagem parcial na simulação
def test_demanda_24000t_gera_4_idas_e_4_voltas_e_26000t_faz_parcial_1x2_sem_desmembrar(tmp_path, caminho_gpkg):
    """Com 1 comboio de 6.000 t:
    - 24.000 t -> 4 viagens cheias (4 idas carregadas + 4 voltas vazias);
    - 26.000 t -> 4 viagens cheias + 1 parcial de 2.000 t com 2 barcaças (1x2 -> 0 desmembramentos na parcial!)."""
    g = carregar_grafo(caminho_gpkg)
    xlsx = tmp_path / "dem.xlsx"
    criar_planilha_modelo(str(xlsx), g)
    preencher_aba_demanda(str(xlsx), [{
        "mes": 2,
        "origem": "Terminal LDC Sao Simao",
        "destino": "Terminal LDC Pederneiras",
        "produto": "Soja",
        "volume_t": 26000.0,
        "empresa": "LDC",
        "observacao": "4 cheias + 1 parcial 2000t",
    }])
    entrada = carregar_entrada(str(xlsx), g)
    ctx = rodar_entrada(g, entrada)
    k = ctx.kpis()

    assert k["demanda"]["mes_inicial"] == 2
    assert k["demanda"]["volume_planejado_t"] == pytest.approx(26000.0)
    assert k["demanda"]["volume_entregue_t"] == pytest.approx(26000.0)
    assert k["demanda"]["viagens_cheias"] == 4
    assert k["demanda"]["viagens_parciais"] == 1
    assert k["geral"]["tonelagem_carregada_t"] == pytest.approx(26000.0)
    assert k["geral"]["tonelagem_descarregada_t"] == pytest.approx(26000.0)
    assert entrada.comboios["LDC1"].viagens_concluidas == 5

    # Na 5ª viagem (parcial de 2.000 t), apenas 2 barcaças foram usadas (1x2) e 0 desmembramentos ocorreram nela!
    inicios = ctx.log.do_tipo("inicio_viagem")
    assert len(inicios) == 5
    parcial = inicios[-1]
    assert parcial.detalhes["parcial"] is True and parcial.detalhes["n_barcacas"] == 2
    # Desmembramentos totais = 4 viagens cheias * 12 (6 ida + 6 volta) + 0 na parcial = 48!
    assert len(ctx.log.do_tipo("desmembra")) == 48
    # Tempo de operação das 2 barcaças na parcial = 2000 t / 500 t/h = 4 h (2 h por barcaça)
    ops_parcial = [e for e in ctx.log.do_tipo("operacao_barcaca") if e.t >= parcial.t and e.detalhes["operacao"] == "carregamento"]
    assert len(ops_parcial) == 2
    assert sum(e.detalhes["duracao_s"] for e in ops_parcial) == pytest.approx(4 * 3600.0)


def test_fluxo_continuo_multi_mes_comecando_em_fevereiro(tmp_path, caminho_gpkg):
    """Demanda em mês 2 (fevereiro = 28 dias) e mês 3 (março): o comboio começa em t=0 (01/fev),
    conclui fevereiro, dorme até t = 28 dias e inicia março automaticamente em fluxo contínuo."""
    g = carregar_grafo(caminho_gpkg)
    xlsx = tmp_path / "dem_cont.xlsx"
    criar_planilha_modelo(str(xlsx), g)
    preencher_aba_demanda(str(xlsx), [
        {"mes": 2, "origem": "Terminal LDC Sao Simao", "destino": "Terminal LDC Pederneiras",
         "produto": "Soja", "volume_t": 6000.0, "empresa": "LDC", "observacao": ""},
        {"mes": 3, "origem": "Terminal LDC Sao Simao", "destino": "Terminal LDC Pederneiras",
         "produto": "Milho", "volume_t": 1500.0, "empresa": "LDC", "observacao": ""},
    ])
    entrada = carregar_entrada(str(xlsx), g)
    ctx = rodar_entrada(g, entrada)
    inicios = ctx.log.do_tipo("inicio_viagem")
    assert len(inicios) == 2
    assert inicios[0].t == pytest.approx(0.0) and inicios[0].detalhes["produto"] == "Soja"
    assert inicios[1].t == pytest.approx(28 * 86400.0) and inicios[1].detalhes["produto"] == "Milho"
    assert inicios[1].detalhes["n_barcacas"] == 1
    k = ctx.kpis()
    assert k["terminais"]["EST74"]["tonelagem_por_produto"] == {"Soja": 6000.0, "Milho": 1500.0}
    assert k["terminais"]["EST17"]["tonelagem_por_produto"] == {"Soja": 6000.0, "Milho": 1500.0}


# ------------------------------------------------------------------------------------------ importador 2025 + validação
def test_importar_demanda_2025_e_rateio_por_tonelagem():
    arq = Path("Demanda/CARGA-HIDROVIA-TIETE-2025-jan-dez.xlsx")
    if not arq.is_file():
        pytest.skip("Arquivo 2025 não encontrado em Demanda/")
    dados = ler_demanda_hidrovia_xlsx(str(arq))
    assert min(m for m, _, _ in dados) == 2                   # janeiro = 0 (manutenção) -> começa em fevereiro
    assert max(m for m, _, _ in dados) == 12
    total = sum(v for _, _, v in dados)
    assert total == pytest.approx(2036255.95, abs=0.1)

    rotas = {
        "LDC": ("Terminal LDC Sao Simao", "Terminal LDC Pederneiras"),
        "TNPM_PBV": ("Terminal Caramuru Alimentos Sao Simao", "Terminal Caramuru Alimentos Pederneiras"),
        "EGTM": ("Terminal Caramuru Alimentos Sao Simao", "Terminal Caramuru Alimentos Pederneiras"),
    }
    pesos = {"LDC": 33360.0, "TNPM_PBV": 48864.0, "EGTM": 19536.0}
    linhas = montar_linhas_demanda_por_tonelagem(dados, rotas, pesos)
    assert sum(l["volume_t"] for l in linhas) == pytest.approx(total, abs=0.05)
    assert {l["empresa"] for l in linhas} == {"LDC", "TNPM_PBV", "EGTM"}


def test_aba_demanda_valida_erros_de_mes_e_empresa(tmp_path, caminho_gpkg):
    g = carregar_grafo(caminho_gpkg)
    xlsx = tmp_path / "dem_err.xlsx"
    criar_planilha_modelo(str(xlsx), g)
    preencher_aba_demanda(str(xlsx), [{
        "mes": 13,
        "origem": "Terminal LDC Sao Simao",
        "destino": "Terminal LDC Pederneiras",
        "produto": "Soja",
        "volume_t": 6000.0,
        "empresa": "EMPRESA_INEXISTENTE",
        "observacao": "",
    }])
    with pytest.raises(ErroEntrada) as err:
        carregar_entrada(str(xlsx), g)
    msg = str(err.value)
    assert "aba Demanda" in msg and "mes" in msg and "EMPRESA_INEXISTENTE" in msg



# ------------------------------------------------------------------------------------------ aquecimento (warm-up)
def test_aquecimento_descarta_transiente_inicial_dos_kpis(tmp_path, caminho_gpkg):
    """Com `aquecimento_s` > 0 as viagens iniciadas antes dele e a espera de fila inicial saem dos KPIs."""
    g = carregar_grafo(caminho_gpkg)
    xlsx = tmp_path / "aq.xlsx"
    criar_planilha_modelo(str(xlsx), g)
    preencher_aba_demanda(str(xlsx), [{
        "mes": 2, "origem": "Terminal LDC Sao Simao", "destino": "Terminal LDC Pederneiras",
        "produto": "Soja", "volume_t": 24000.0, "empresa": "LDC", "observacao": "4 cheias",
    }])
    ctx = rodar_entrada(g, carregar_entrada(str(xlsx), g))
    k0 = ctx.kpis()
    ctx.params.aquecimento_s = 5 * 86400.0
    k1 = ctx.kpis()
    assert len(k1["viagens"]) < len(k0["viagens"])
    assert k1["geral"]["tempo_total_s"] == pytest.approx(k0["geral"]["tempo_total_s"] - 5 * 86400.0)
    assert k1["geral"]["total_eventos"] < k0["geral"]["total_eventos"]


def test_partida_escalonada_elimina_fila_inicial_artificial_em_sao_simao(tmp_path, caminho_gpkg):
    """Com `partida_escalonada=True`, 4 comboios em t=0 partem distribuídos em 1 ciclo, zerando
    a fila artificial em São Simão (EST74) sem alterar a virada simultânea dos meses seguintes."""
    g = carregar_grafo(caminho_gpkg)
    xlsx = tmp_path / "esc.xlsx"
    criar_planilha_modelo(str(xlsx), g)
    wb = load_workbook(str(xlsx))
    for row in wb["Comboios"].iter_rows(min_row=2, max_row=2):
        row[2].value = 4                                  # 4 comboios LDC (4 x 6.000 t = 24.000 t)
    wb["Viagens"].delete_rows(2, wb["Viagens"].max_row)
    wb.save(str(xlsx))
    preencher_aba_demanda(str(xlsx), [
        {"mes": 2, "origem": "Terminal LDC Sao Simao", "destino": "Terminal LDC Pederneiras",
         "produto": "Soja", "volume_t": 24000.0, "empresa": "LDC", "observacao": "1 viagem por comboio em fev"},
        {"mes": 3, "origem": "Terminal LDC Sao Simao", "destino": "Terminal LDC Pederneiras",
         "produto": "Milho", "volume_t": 6000.0, "empresa": "LDC", "observacao": "virada em 28d"},
    ])

    ent = carregar_entrada(str(xlsx), g)
    # Sem escalonamento: os 4 comboios entram na fila em EST74 juntos em t=0 (> 30 h de fila acumulada)
    k_sem = rodar_entrada(g, ent, partida_escalonada=False, until_s=28 * 86400.0).kpis()
    assert k_sem["terminais"]["EST74"]["espera_fila_total_s"] > 30 * 3600.0

    # Com escalonamento: partidas de fev escalonadas em 1 ciclo -> 0 h de fila inicial em EST74; março parte em t = 28d
    ctx_esc = rodar_entrada(g, ent, partida_escalonada=True)
    inicios = ctx_esc.log.do_tipo("inicio_viagem")
    inicios_fev = [e.t for e in inicios if e.detalhes["mes"] == 2]
    inicios_mar = [e.t for e in inicios if e.detalhes["mes"] == 3]
    assert len(inicios_fev) == 4
    assert inicios_fev[0] == pytest.approx(0.0)
    assert inicios_fev == sorted(inicios_fev) and len(set(inicios_fev)) == 4
    assert inicios_mar == [pytest.approx(28 * 86400.0)]

    k_esc = ctx_esc.kpis()
    assert k_esc["terminais"]["EST74"]["espera_fila_total_s"] == pytest.approx(0.0)
