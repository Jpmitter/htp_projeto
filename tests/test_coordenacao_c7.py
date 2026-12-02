"""C7 — testes unitários da decomposição eclusas vs pontes e consolidação de janelas W."""
import pytest

from experimento_coordenacao_c7 import JANELAS_MIN_PADRAO, consolidar_c7, extrair_decomposicao_c7


def test_janelas_padrao_c7():
    assert JANELAS_MIN_PADRAO == (0.0, 15.0, 30.0, 50.0, 90.0)


def _kpis_sinteticos(*, pares_ecl=0, pares_pon=0, ecl=100, trav_p=60,
                     fila_ecl_h=20.0, fila_pon_h=5.0, fila_term_h=30.0,
                     esp_suc_ecl_h=0.0, esp_exp_ecl_h=0.0, esp_suc_pon_h=0.0, ciclo_h=180.0):
    esp_ecl_s = (esp_suc_ecl_h + esp_exp_ecl_h) * 3600.0
    esp_pon_s = esp_suc_pon_h * 3600.0
    return {
        "geral": {
            "tempo_total_s": 100 * 86400.0, "tempo_total_h": 2400.0, "total_eventos": 1000,
            "distancia_total_km": 10000.0, "tonelagem_carregada_t": 60000.0, "tonelagem_descarregada_t": 60000.0,
            "vel_comercial_transito_media_kmh": 8.8, "vel_comercial_ciclo_livre_media_kmh": 7.5,
            "vel_comercial_efetiva_media_kmh": 7.2,
        },
        "viagens": {"V1": {"tempo_ciclo_h": ciclo_h, "tempo_ciclo_s": ciclo_h * 3600.0, "distancia_km": 1432.0}},
        "coordenacao": {
            "total_eclusagens": ecl, "total_eclusagens_vazias": 30,
            "total_travessias": trav_p, "total_travessias_vazias": 10,
            "n_pareamentos": pares_ecl + pares_pon,
            "passagens_com_coordenacao": 4 * (pares_ecl + pares_pon),
            "passagens_sem_coordenacao": 6 * (pares_ecl + pares_pon),
            "passagens_economizadas": 2 * (pares_ecl + pares_pon),
            "eclusagens_economizadas_pares": 2 * pares_ecl,
            "travessias_economizadas_pares": 2 * pares_pon,
            "esperas_parceiro": pares_ecl + pares_pon + (1 if esp_exp_ecl_h > 0 else 0),
            "parceiros_nao_vieram": 1 if esp_exp_ecl_h > 0 else 0,
            "espera_parceiro_sucesso_s": (esp_suc_ecl_h + esp_suc_pon_h) * 3600.0,
            "espera_parceiro_expirada_s": esp_exp_ecl_h * 3600.0,
            "espera_parceiro_total_s": esp_ecl_s + esp_pon_s,
        },
        "estruturas": {
            "EST36": {
                "nome": "Eclusa de Nova Avanhandava", "tipo": "eclusa",
                "espera_fila_total_s": fila_ecl_h * 3600.0, "desmembramentos": 20, "reposicionamentos": 5,
                "pareamentos": pares_ecl, "eclusagens": ecl, "eclusagens_vazias": 30,
                "travessias": 0, "travessias_vazias": 0,
                "espera_parceiro_sucesso_s": esp_suc_ecl_h * 3600.0,
                "espera_parceiro_expirada_s": esp_exp_ecl_h * 3600.0,
                "espera_parceiro_total_s": esp_ecl_s,
                "utilizacao": 0.42, "utilizacao_so_camara": 0.23,
            },
            "EST34": {
                "nome": "Ponte SP425", "tipo": "ponte",
                "espera_fila_total_s": fila_pon_h * 3600.0, "desmembramentos": 10, "reposicionamentos": 0,
                "pareamentos": pares_pon, "eclusagens": 0, "eclusagens_vazias": 0,
                "travessias": trav_p, "travessias_vazias": 10,
                "espera_parceiro_sucesso_s": esp_pon_s,
                "espera_parceiro_expirada_s": 0.0,
                "espera_parceiro_total_s": esp_pon_s,
                "utilizacao": 0.19, "utilizacao_so_camara": 0.0,
            },
        },
        "terminais": {
            "EST74": {"espera_fila_total_s": fila_term_h * 3600.0, "utilizacao_bercos": 0.54},
            "EST17": {"espera_fila_total_s": 0.0, "utilizacao_bercos": 0.55},
        },
        "zonas_criticas": {},
        "auditoria_velocidade": {},
    }


def test_decomposicao_e_consolidacao_eclusas_vs_pontes():
    sem = extrair_decomposicao_c7(_kpis_sinteticos(ecl=100, trav_p=60, fila_ecl_h=20.0, fila_pon_h=5.0, ciclo_h=182.0))
    com = extrair_decomposicao_c7(_kpis_sinteticos(
        pares_ecl=6, pares_pon=2, ecl=88, trav_p=56, fila_ecl_h=12.0, fila_pon_h=3.5,
        esp_suc_ecl_h=1.5, esp_exp_ecl_h=0.5, esp_suc_pon_h=0.4, ciclo_h=181.0,
    ))
    assert com["pareamentos_total"] == 8
    assert com["pareamentos_eclusas"] == 6 and com["pareamentos_pontes"] == 2
    assert com["espera_parceiro_eclusas_h"] == pytest.approx(2.0)
    assert com["espera_parceiro_pontes_h"] == pytest.approx(0.4)

    dfs = consolidar_c7({(500.0, False, "sem", 0.0): sem, (500.0, True, "global", 50.0): com}, {})
    r = dfs["resumo"].iloc[0]
    assert r["eclusagens_economizadas"] == 12
    assert r["travessias_pontes_economizadas"] == 4
    assert r["fila_eclusas_poupada_h"] == pytest.approx(8.0)
    assert r["fila_pontes_poupada_h"] == pytest.approx(1.5)
    assert r["saldo_liquido_eclusas_h"] == pytest.approx(8.0 - 2.0)
    assert r["saldo_liquido_pontes_h"] == pytest.approx(1.5 - 0.4)
    assert r["saldo_liquido_estruturas_h"] == pytest.approx((8.0 + 1.5) - 2.4)
    assert r["variacao_ciclo_h"] == pytest.approx(-1.0)
