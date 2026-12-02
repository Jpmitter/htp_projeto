"""Testes automatizados da Etapa 3 (C5 Parte 2) — Pipeline em escadas duplas (b2) e distância dos P.E.s."""
import pytest

from htp import Parametros, Roteador, comboio_padrao, rodar_cenario
from htp.eclusa import GeometriaEclusa


def test_c5_p2_pipeline_escada_dupla_reduz_ciclo_em_nova_avanhandava_mas_nao_em_bariri(grafo):
    """b2: em Nova Avanhandava (EST36, 2 câmaras), pipeline=True reduz pela metade o tempo de câmara
    das passagens >= 2; em Bariri (EST22, 1 câmara), não altera nada."""
    # EST36 (Nova Avanhandava, 2 câmaras)
    geo36 = GeometriaEclusa(grafo, "EST36")
    c_base = comboio_padrao("A")
    r36 = Roteador(grafo).rota(geo36.pontas["jusante"], geo36.pontas["montante"], c_base)
    ctx_sem = rodar_cenario(grafo, [(comboio_padrao("A1"), r36, 0.0)],
                            Parametros(eclusa_pipeline_escada_dupla=False))
    ctx_com = rodar_cenario(grafo, [(comboio_padrao("A2"), r36, 0.0)],
                            Parametros(eclusa_pipeline_escada_dupla=True))
    d_sem = [e.detalhes["duracao_s"] for e in ctx_sem.log.do_tipo("fim_eclusagem")]
    d_com = [e.detalhes["duracao_s"] for e in ctx_com.log.do_tipo("fim_eclusagem")]
    assert len(d_sem) == 3 and len(d_com) == 3
    assert d_com[0] == pytest.approx(d_sem[0])
    assert d_com[1] == pytest.approx(0.5 * d_sem[1])
    assert d_com[2] == pytest.approx(0.5 * d_sem[2])
    assert ctx_com.env.now < ctx_sem.env.now

    # EST22 (Bariri, 1 câmara): pipeline=True não altera
    geo22 = GeometriaEclusa(grafo, "EST22")
    r22 = Roteador(grafo).rota(geo22.pontas["jusante"], geo22.pontas["montante"], comboio_padrao("B"))
    t22_sem = rodar_cenario(grafo, [(comboio_padrao("B1"), r22, 0.0)],
                            Parametros(eclusa_pipeline_escada_dupla=False)).env.now
    t22_com = rodar_cenario(grafo, [(comboio_padrao("B2"), r22, 0.0)],
                            Parametros(eclusa_pipeline_escada_dupla=True)).env.now
    assert t22_com == pytest.approx(t22_sem)


def test_c5_p2_fator_distancia_pe_escala_deslocamento_entre_pes(grafo):
    """Multiplicar os arcos de aproximação/P.E. por 0.5 e 1.5 reduz/aumenta proporcionalmente o
    tempo de deslocamento entre P.E.s mantendo o tempo de câmara inalterado."""
    geo = GeometriaEclusa(grafo, "EST22")
    r = Roteador(grafo).rota(geo.pontas["jusante"], geo.pontas["montante"], comboio_padrao("C"))

    res = {}
    for fat in (0.5, 1.0, 1.5):
        ctx = rodar_cenario(grafo, [(comboio_padrao("C"), r, 0.0)],
                            Parametros(fator_distancia_pe_eclusa=fat))
        est = ctx.kpis()["estruturas"]["EST22"]
        res[fat] = est

    assert res[0.5]["tempo_camara_s"] == pytest.approx(res[1.0]["tempo_camara_s"])
    assert res[1.5]["tempo_camara_s"] == pytest.approx(res[1.0]["tempo_camara_s"])
    assert res[0.5]["tempo_deslocamento_pe_s"] < res[1.0]["tempo_deslocamento_pe_s"] < res[1.5]["tempo_deslocamento_pe_s"]
