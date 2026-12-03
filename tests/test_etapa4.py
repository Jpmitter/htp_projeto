"""Etapa 4: frota-padrão (dimensões do usuário), rota São Simão -> Pederneiras e planejador de desmembramento.

Foco no eixo São Simão (comboio cheio, descendo para Pederneiras no sentido do estudo) -> Pederneiras."""
import itertools

import pytest

from htp import (Roteador, SemRota, comboio_padrao, planejar_desmembramento, ImpossivelDesmembrar)
from htp.desmembramento import PlanoPassagens
from htp.limites import LimitesArco
from htp.modelos import Dimensoes, TipoSegmento


def _nos_terminal(grafo, trecho_do_nome):
    return [n for e in grafo.terminais().values() if trecho_do_nome in (e.nome or "")
            for n in e.nos if grafo.nos[n].tipo == "Terminal" and grafo.nos[n].estado == "Operante"]


@pytest.fixture(scope="module")
def pares(grafo):
    ss, pe = _nos_terminal(grafo, "Sao Simao"), _nos_terminal(grafo, "Pederneiras")
    assert len(ss) == 1 and len(pe) == 1          # Apenas terminais LDC operantes em São Simão (EST74) e Pederneiras (EST17)
    return list(itertools.product(ss, pe))


# ------------------------------------------------------------------------------------------ frota-padrão
def test_dimensoes_do_comboio_padrao():
    c = comboio_padrao("C1")
    d = c.dimensoes()
    assert d.comp_m == pytest.approx(18.5 + 2 * 59.44) and d.boca_m == pytest.approx(2 * 10.67)
    assert d.calado_m == 2.7
    assert c.dimensoes_minimas().comp_m == pytest.approx(18.5 + 59.44)
    # vazio: o calado de 2,20 m é do empurrador (as chatas vazias têm 0,45 m)
    assert comboio_padrao("C2", carregado=False).dimensoes().calado_m == 2.2


# ------------------------------------------------------------------------------------------ rota
def test_rota_cheia_sao_simao_pederneiras(grafo, pares):
    c = comboio_padrao("C1")
    for orig, dest in pares:
        rota = Roteador(grafo).rota(orig, dest, c)
        assert 645_000 < rota.extensao_m < 660_000
        assert rota.nos[0] == orig and rota.nos[-1] == dest
        estruturas = [s.estrutura_id for s in rota.segmentos if s.estrutura_id]
        assert {"EST22", "EST28", "EST33", "EST36"} <= set(estruturas)      # as 4 eclusas do eixo
        tipos = [s.tipo for s in rota.segmentos]
        assert tipos.count(TipoSegmento.ECLUSA) == 4
        for s1, s2 in zip(rota.segmentos, rota.segmentos[1:]):
            assert s1.nos[-1] == s2.nos[0]


def test_calado_2_8_nao_tem_rota_pela_norma(grafo, pares):
    """Calado 2,8 m (típico informado) excede os 2,7 m da norma na rota: não existe rota, e o motivo é explícito."""
    orig, dest = pares[0]
    with pytest.raises(SemRota) as e:
        Roteador(grafo).rota(orig, dest, comboio_padrao("C1", calado_carregada_m=2.8))
    assert e.value.bloqueios and all("calado" in m and "2.7" in m for _, m in e.value.bloqueios)


def test_rota_de_volta_vazio(grafo, pares):
    orig, dest = pares[0]
    ida = Roteador(grafo).rota(orig, dest, comboio_padrao("C1"))
    volta = Roteador(grafo).rota(dest, orig, comboio_padrao("C2", carregado=False))
    assert volta.dim.calado_m == 2.2
    assert set(volta.nos) == set(ida.nos)


def test_seis_estruturas_exigem_desmembramento(grafo, pares):
    orig, dest = pares[0]
    rota = Roteador(grafo).rota(orig, dest, comboio_padrao("C1"))
    ids = [rota.segmentos[i].estrutura_id for i in rota.segmentos_a_desmembrar()]
    assert sorted(ids) == ["EST22", "EST28", "EST29", "EST33", "EST34", "EST36"]     # 4 eclusas + 2 pontes
    assert {grafo.estruturas[i].tipo for i in ids} == {TipoSegmento.ECLUSA, TipoSegmento.PONTE}


# ------------------------------------------------------------------------------------------ planejador (sintético)
L11 = LimitesArco("R", (Dimensoes(138.5, 11.0, 2.7),))


def test_duplo_em_estrutura_de_11_m_vira_2_grupos_de_1_linha():
    c = comboio_padrao("C1")
    plano = planejar_desmembramento(c, L11, "descendo", estrutura_id="EST36")
    assert plano.n_grupos() == 2 and plano.n_passagens() == 3 and plano.n_vazias() == 1       # 2k-1
    assert [p.sentido for p in plano.passagens] == ["descendo", "subindo", "descendo"]
    assert plano.linhas_por_grupo_max == 1 and plano.chatas_por_linha_max == 2
    for p in plano.passagens:
        if p.chatas:
            assert L11.admite(p.dim) and len(p.chatas) == 2
        else:
            assert p.dim is None and p.chatas == []
    todas = [ch.id for p in plano.passagens for ch in p.chatas]
    assert sorted(todas) == sorted(ch.id for l in c.linhas for ch in l)      # nenhuma chata perdida ou repetida
    assert plano.estrutura_id == "EST36"


def test_sem_desmembrar_quando_cabe():
    plano = planejar_desmembramento(comboio_padrao("C1"), LimitesArco("R", (Dimensoes(138.5, 22.0, 2.7),)))
    assert plano.n_passagens() == 1 and plano.n_grupos() == 1 and plano.n_vazias() == 0


def test_limite_de_comprimento_corta_as_linhas():
    """97,5 x 22 m: as 2 linhas ficam lado a lado, com 1 chata cada => 2 grupos de 2 chatas (2 linhas x 1)."""
    lim = LimitesArco("R", (Dimensoes(97.5, 22.0, 2.7),))
    plano = planejar_desmembramento(comboio_padrao("C1"), lim)
    assert plano.n_grupos() == 2 and plano.linhas_por_grupo_max == 2 and plano.chatas_por_linha_max == 1
    assert all(lim.admite(p.dim) for p in plano.passagens if p.chatas)


def test_boca_e_comprimento_limitados_geram_4_grupos():
    plano = planejar_desmembramento(comboio_padrao("C1"), LimitesArco("R", (Dimensoes(97.5, 11.0, 2.7),)))
    assert plano.n_grupos() == 4 and plano.n_passagens() == 7


def test_escolhe_a_alternativa_com_menos_grupos():
    lim = LimitesArco("R", (Dimensoes(138.5, 11.0, 2.7), Dimensoes(200.5, 22.0, 2.7)))
    assert planejar_desmembramento(comboio_padrao("C1"), lim).n_passagens() == 1     # a 2ª alternativa comporta tudo


def test_calado_nao_se_resolve_desmembrando():
    lim = LimitesArco("R041", (Dimensoes(138.5, 11.0, 2.0),))
    with pytest.raises(ImpossivelDesmembrar, match="calado"):
        planejar_desmembramento(comboio_padrao("C1"), lim)


def test_chata_larga_demais():
    lim = LimitesArco("R", (Dimensoes(138.5, 10.0, 2.7),))        # chata tem 10,67 m
    with pytest.raises(ImpossivelDesmembrar):
        planejar_desmembramento(comboio_padrao("C1"), lim)


def test_sentido_none_usa_ida_e_retorno():
    plano = planejar_desmembramento(comboio_padrao("C1"), L11)
    assert [p.sentido for p in plano.passagens] == ["ida", "retorno", "ida"]


# ------------------------------------------------------------------------------------------ planejador na rota real
def test_planos_ao_longo_da_rota_real(grafo, pares):
    c = comboio_padrao("C1")
    orig, dest = pares[0]
    rota = Roteador(grafo).rota(orig, dest, c)
    for i in rota.segmentos_a_desmembrar():
        seg = rota.segmentos[i]
        plano = planejar_desmembramento(c, seg.limites, seg.sentido, estrutura_id=seg.estrutura_id)
        assert plano.n_grupos() == 2 and plano.n_passagens() == 3             # 1 linha de 2 chatas por grupo
        assert plano.linhas_por_grupo_max == 1 and plano.chatas_por_linha_max == 2
        assert all(seg.limites.admite(p.dim) for p in plano.passagens if p.chatas)
