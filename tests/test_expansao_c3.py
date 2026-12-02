"""C3 — testes do backhaul (carga de retorno com mesma formação de barcaças) e escalamento de demanda."""
import pandas as pd
import pytest

from experimento_expansao_c3 import calcular_limiar_70pct, montar_demanda_escalada
from htp import carregar_entrada, criar_planilha_modelo, preencher_aba_demanda, rodar_entrada


def test_backhaul_volta_carregado_com_mesma_formacao_de_barcacas(tmp_path, grafo):
    """Com demanda de ida 6.000 t (4 barcaças) e retorno parcial de 2.000 t, o comboio volta carregado
    com as MESMAS 4 barcaças (sem teletransporte) e conserva 100% da massa nos dois sentidos."""
    arq = tmp_path / "backhaul.xlsx"
    criar_planilha_modelo(str(arq), grafo)
    preencher_aba_demanda(str(arq), [
        {"mes": 2, "origem": "Terminal LDC Sao Simao", "destino": "Terminal LDC Pederneiras",
         "produto": "Soja", "volume_t": 6000.0, "empresa": "LDC", "observacao": "ida cheia"},
        {"mes": 2, "origem": "Terminal LDC Pederneiras", "destino": "Terminal LDC Sao Simao",
         "produto": "Retorno_30pct", "volume_t": 2000.0, "empresa": "LDC", "observacao": "retorno parcial"},
    ])
    ent = carregar_entrada(str(arq), grafo)
    ctx = rodar_entrada(grafo, ent, coordenacao=False)
    k = ctx.kpis()

    assert k["demanda"]["volume_planejado_t"] == pytest.approx(8000.0)
    assert k["demanda"]["volume_entregue_t"] == pytest.approx(8000.0)
    assert k["geral"]["tonelagem_carregada_t"] == pytest.approx(8000.0)
    assert k["geral"]["tonelagem_descarregada_t"] == pytest.approx(8000.0)

    voltas = ctx.log.do_tipo("inicio_volta")
    assert len(voltas) == 1
    assert voltas[0].detalhes["carregado"] is True
    assert voltas[0].detalhes["n_barcacas"] == 4
    assert voltas[0].detalhes["tonelagem_alvo_t"] == pytest.approx(2000.0)


def test_montar_demanda_escalada_conserva_proporcoes_e_limiar_70pct():
    linhas = montar_demanda_escalada(1.5, pct_retorno=0.30)
    ida = sum(l["volume_t"] for l in linhas if "Sao Simao" in l["origem"])
    ret = sum(l["volume_t"] for l in linhas if "Pederneiras" in l["origem"])
    assert ida == pytest.approx(2036255.95 * 1.5, rel=1e-4)
    assert ret == pytest.approx(ida * 0.30, rel=1e-4)

    df = pd.DataFrame([
        {"mult": 1.0, "pct_retorno": 0.0, "volume_total_mt": 2.0, "util_est36_anual": 0.45, "util_est36_ago": 0.60},
        {"mult": 1.5, "pct_retorno": 0.0, "volume_total_mt": 3.0, "util_est36_anual": 0.70, "util_est36_ago": 0.85},
        {"mult": 2.0, "pct_retorno": 0.0, "volume_total_mt": 4.0, "util_est36_anual": 0.90, "util_est36_ago": 0.98},
    ])
    lim = calcular_limiar_70pct(df)
    anual = lim[lim["metrica"] == "EST36 média anual"].iloc[0]
    ago = lim[lim["metrica"] == "EST36 pico de agosto"].iloc[0]
    assert anual["tonelagem_cruzamento_70pct_mt"] == pytest.approx(3.0)
    assert ago["tonelagem_cruzamento_70pct_mt"] == pytest.approx(2.4)
