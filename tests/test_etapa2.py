"""Etapa 2: limites por arco, correnteza da BR-487, roteador e decisão desmembrar x sem rota.

As dimensões de chatas e empurradores aqui são FIXTURES de teste (não são dados do projeto)."""
import warnings

import pytest

from htp import Chata, Comboio, Empurrador, Parametros, Roteador, SemRota, carregar_grafo
from htp.limites import LimitesArco, combinar, construir_limites
from htp.modelos import Dimensoes, TipoSegmento


@pytest.fixture(scope="session")
def grafo2(caminho_gpkg):
    return carregar_grafo(caminho_gpkg)


def chata(boca=11.0, comp=60.0, calado=2.5, vazio=None, id="c"):
    return Chata(id, "EmpA", comp, boca, calado, calado_vazio_m=vazio)


def comboio(linhas=2, por_linha=2, boca=11.0, comp=60.0, calado=2.5, vazio=None, vel=8.0, carregado=True):
    emp = Empurrador("E1", "EmpA", 18.5, vel_carregado_nos=vel, vel_vazio_nos=vel)
    ls = [[chata(boca, comp, calado, vazio, f"c{i}{j}") for j in range(por_linha)] for i in range(linhas)]
    return Comboio("C1", emp, ls, carregado=carregado)


# ---------------------------------------------------------------------------------------- frota
def test_dimensoes_do_comboio():
    d = comboio().dimensoes()
    assert d == Dimensoes(18.5 + 120.0, 22.0, 2.5)          # Duplo-Tietê: 138,5 x 22 m
    assert comboio().dimensoes_minimas() == Dimensoes(18.5 + 60.0, 11.0, 2.5)


def test_calado_vazio_e_carregado():
    c = comboio(calado=2.5, vazio=0.8)
    assert c.dimensoes(carregado=True).calado_m == 2.5
    assert c.dimensoes(carregado=False).calado_m == 0.8
    assert comboio(calado=2.5).dimensoes(carregado=False).calado_m == 2.5   # sem calado vazio: conservador


def test_empurrador_pode_ditar_boca_e_calado():
    c = comboio()
    c.empurrador.boca_m, c.empurrador.calado_m = 25.0, 3.0
    d = c.dimensoes()
    assert d.boca_m == 25.0 and d.calado_m == 3.0


def test_comboio_sem_chatas():
    with pytest.raises(ValueError):
        Comboio("x", Empurrador("e", "A", 18.0), [[]]).dimensoes()


# ---------------------------------------------------------------------------------------- limites
def test_admite_com_alternativas():
    lim = LimitesArco("R", (Dimensoes(138.5, 22.0, 2.7), Dimensoes(200.5, 16.0, 3.7)))
    assert lim.admite(Dimensoes(138.5, 22.0, 2.5))
    assert lim.admite(Dimensoes(200.0, 16.0, 3.5))
    assert not lim.admite(Dimensoes(200.0, 22.0, 2.5))      # comp da 1ª e boca da 2ª: mistura não vale
    assert not lim.admite(Dimensoes(138.5, 22.0, 3.0))      # calado só cabe na 2ª, mas a boca não


def test_calado_nulo_nao_restringe():
    lim = LimitesArco("R", (Dimensoes(97.5, 22.0, None),))
    assert lim.admite(Dimensoes(97.5, 22.0, 9.9))


def test_explica_recusa():
    lim = LimitesArco("R041", (Dimensoes(138.5, 11.0, 2.7),))
    assert "calado" in lim.explica_recusa(Dimensoes(100, 10, 3.0))
    assert "não cabem" in lim.explica_recusa(Dimensoes(138.5, 22.0, 2.5))
    assert lim.explica_recusa(Dimensoes(100, 10, 2.5)) is None


def test_combinar_equivale_a_E_logico():
    a = LimitesArco("R1", (Dimensoes(138.5, 22.0, 2.7), Dimensoes(200.5, 16.0, 3.7)), vel_max_nos=4.0)
    b = LimitesArco("R2", (Dimensoes(150.0, 11.0, None),), vel_max_nos=None)
    c = combinar([a, b])
    assert c.id_regra == "R1+R2" and c.vel_max_nos == 4.0
    for dim in [Dimensoes(138.5, 11.0, 2.5), Dimensoes(150.0, 11.0, 3.5), Dimensoes(150.0, 12.0, 2.5),
                Dimensoes(200.0, 11.0, 3.0), Dimensoes(100.0, 5.0, 4.0)]:
        assert c.admite(dim) == (a.admite(dim) and b.admite(dim))


# ---------------------------------------------------------------------------------------- correnteza (do gpkg v11)
def test_sentido_corrente_vem_do_gpkg(grafo2):
    assert grafo2.sentido_corrente("TR_PPEnM21_PPEM21", "PPEnM21") == "descendo"   # Ponte BR-487 (EST77)
    assert grafo2.sentido_corrente("TR_PPEnM21_PPEM21", "PPEM21") == "subindo"
    assert grafo2.sentido_corrente("TR_PPEnM21_PPSJ21", "PPEnM21") == "descendo"
    assert grafo2.sentido_corrente("TR_PPEM22_PPSJ22", "PPEM22") == "descendo"     # Ponte BR-163 (EST78)
    assert grafo2.sentido_corrente("TR_PPEM22_PPSJ22", "PPSJ22") == "subindo"
    assert grafo2.sentido_corrente("TR_PCM1_PI21", "PCM1") == "descendo"           # canal aberto
    assert grafo2.sentido_corrente("TR_PCM1_PI21", "PI21") == "subindo"


def test_largura_max_subindo_so_quando_subindo(grafo2):
    assert grafo2.limites("TR_PPEnM21_PPEM21", "descendo").formacoes_permitidas[0].boca_m == 22.0
    assert grafo2.limites("TR_PPEnM21_PPEM21", "subindo").formacoes_permitidas[0].boca_m == 11.0
    assert grafo2.limites("TR_PPEnM21_PPEM21", None).formacoes_permitidas[0].boca_m == 22.0


def test_carregar_grafo_sem_csv_manual_nao_emite_aviso(caminho_gpkg, tmp_path):
    import shutil
    cp = tmp_path / "g.gpkg"
    shutil.copy(caminho_gpkg, cp)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        g = carregar_grafo(str(cp))
    assert g.sentido_corrente("TR_PPEnM21_PPEM21", "PPEnM21") == "descendo"


# ---------------------------------------------------------------------------------------- roteador
def _terminais_operantes(grafo):
    saida = []
    for e in grafo.terminais().values():
        no = next(n for n in e.nos if grafo.nos[n].tipo == "Terminal")
        if grafo.nos[no].estado == "Operante":
            saida.append((grafo.nos[no].dist_origem_km, no, e.id))
    return sorted(saida)


def test_rota_entre_terminais_distantes(grafo2):
    ts = _terminais_operantes(grafo2)
    (_, orig, eo), (_, dest, ed) = ts[0], ts[-1]
    rota = Roteador(grafo2).rota(orig, dest, comboio(linhas=1, por_linha=1))
    assert rota.nos[0] == orig and rota.nos[-1] == dest
    assert rota.segmentos[0].estrutura_id == eo and rota.segmentos[-1].estrutura_id == ed
    # nenhum terminal alheio na rota
    alheios = {s.estrutura_id for s in rota.segmentos if s.tipo is TipoSegmento.TERMINAL} - {eo, ed}
    assert alheios == set()
    # continuidade e soma de extensões
    for s1, s2 in zip(rota.segmentos, rota.segmentos[1:]):
        assert s1.nos[-1] == s2.nos[0]
    soma = sum(grafo2.arco_entre(u, v).extensao_m for u, v in zip(rota.nos, rota.nos[1:]))
    assert rota.extensao_m == pytest.approx(soma)
    assert any(s.tipo is TipoSegmento.ECLUSA for s in rota.segmentos)


def test_ida_e_volta_mesmo_conjunto_de_nos(grafo2):
    ts = _terminais_operantes(grafo2)
    (_, orig, _), (_, dest, _) = ts[3], ts[-4]
    r = Roteador(grafo2)
    c = comboio(linhas=1, por_linha=1)
    ida = r.rota(orig, dest, c)
    volta = r.rota(dest, orig, c, carregado=False)
    assert set(ida.nos) == set(volta.nos)
    assert ida.extensao_m == pytest.approx(volta.extensao_m)


def test_rota_origem_igual_destino(grafo2):
    r = Roteador(grafo2).rota("PT2", "PT2", comboio())
    assert r.segmentos == [] and r.nos == ["PT2"]


def test_duplo_tiete_desmembra_na_eclusa_de_barra_bonita(grafo2):
    a = next(a for a in grafo2.arcos_da_estrutura("EST08") if a.tipo_topologico == "Câmara Eclusa")
    rota = Roteador(grafo2).rota(a.pmi, a.pjf, comboio(calado=2.5))     # 22 m de boca, eclusa de 11 m
    idx = rota.segmentos_a_desmembrar()
    assert idx and all(rota.segmentos[i].tipo is TipoSegmento.ECLUSA for i in idx)
    sem = Roteador(grafo2).rota(a.pmi, a.pjf, comboio(linhas=1, por_linha=2, calado=2.5))   # 11 m: cabe
    assert sem.segmentos_a_desmembrar() == []


def test_chata_larga_demais_nao_tem_rota(grafo2):
    a = next(a for a in grafo2.arcos_da_estrutura("EST08") if a.tipo_topologico == "Câmara Eclusa")
    with pytest.raises(SemRota) as e:
        Roteador(grafo2).rota(a.pmi, a.pjf, comboio(linhas=1, por_linha=1, boca=12.5, calado=2.5))
    assert e.value.bloqueios and "não cabem" in e.value.bloqueios[0][1]


def test_calado_acima_do_permitido_nao_tem_rota(grafo2):
    a = next(a for a in grafo2.arcos_da_estrutura("EST08") if a.tipo_topologico == "Câmara Eclusa")
    with pytest.raises(SemRota) as e:
        Roteador(grafo2).rota(a.pmi, a.pjf, comboio(calado=3.0))
    assert any("calado" in m for _, m in e.value.bloqueios)
    # a mesma formação, VAZIA (calado vazio 0,8 m), tem rota
    assert Roteador(grafo2).rota(a.pmi, a.pjf, comboio(calado=3.0, vazio=0.8), carregado=False).nos


def test_nos_inoperantes_nao_sao_destino(grafo2):
    with pytest.raises(SemRota, match="inoperante"):
        Roteador(grafo2).rota("PT2", "PT1", comboio())          # PT1 = Terminal Conchas (Inoperante)


def _grafo_novo(caminho_gpkg, tmp_path):
    return carregar_grafo(caminho_gpkg)


def test_navegabilidade_e_so_comparacao_de_calado(caminho_gpkg, tmp_path):
    """Não existe 'calado navegável' fixo: o arco de 2,7 m deixa passar <= 2,7 m e barra 3,0 m;
    e arcos omissos sem dados na planilha (TR_PCM1_PI21) não bloqueiam."""
    from dataclasses import replace
    g = _grafo_novo(caminho_gpkg, tmp_path)
    arco = g.arcos["TR_PPSJ4_PCM8"]
    assert arco.envelope.calado_m == 2.7
    raso = comboio(linhas=1, por_linha=1, calado=2.6)
    assert Roteador(g).rota(arco.pmi, arco.pjf, raso).nos == [arco.pmi, arco.pjf]
    with pytest.raises(SemRota) as e:
        Roteador(g).rota(arco.pmi, arco.pjf, comboio(linhas=1, por_linha=1, calado=3.0))
    assert any("calado" in m for _, m in e.value.bloqueios)
    # Arco omisso (R001): sem dados na planilha não bloqueia passagem (se nós forem operantes)
    for n in ("PCM1", "PI21"):
        g.nos[n] = replace(g.nos[n], estado="Operante")
    omisso = g.arcos["TR_PCM1_PI21"]
    assert Roteador(g).rota(omisso.pmi, omisso.pjf, comboio(linhas=1, por_linha=1, calado=3.0)).nos == [omisso.pmi, omisso.pjf]


def test_no_inoperante_no_meio_do_caminho_bloqueia(caminho_gpkg, tmp_path):
    from dataclasses import replace
    g = _grafo_novo(caminho_gpkg, tmp_path)
    ts = _terminais_operantes(g)
    orig, dest = ts[0][1], ts[2][1]
    c = comboio(linhas=1, por_linha=1)
    meio = Roteador(g).rota(orig, dest, c).nos[len(Roteador(g).rota(orig, dest, c).nos) // 2]
    g.nos[meio] = replace(g.nos[meio], estado="Inoperante")
    with pytest.raises(SemRota) as e:
        Roteador(g).rota(orig, dest, c)
    assert any("inoperante" in m for _, m in e.value.bloqueios)


def test_ponte_br487_subindo_exige_desmembrar_boca_22(grafo2):
    ordem = ["PPEnM21", "PPEM21", "PPEJ21", "PPSJ21"]
    c = comboio(linhas=2, por_linha=1, comp=40.0, calado=2.0)       # 22 m de boca, comp 58,5 m
    r = Roteador(grafo2)
    desc = r.rota("PPEnM21", "PPSJ21", c)       # descendo: o limite é 22 m => cabe
    subi = r.rota("PPSJ21", "PPEnM21", c)       # subindo: limite 11 m => desmembra
    assert desc.segmentos[0].sentido == "descendo" and desc.segmentos_a_desmembrar() == []
    assert subi.segmentos[0].sentido == "subindo" and subi.segmentos_a_desmembrar() == [0]


def test_custo_de_desmembramento_e_parametro(grafo2):
    a = next(a for a in grafo2.arcos_da_estrutura("EST08") if a.tipo_topologico == "Câmara Eclusa")
    r0 = Roteador(grafo2, Parametros(custo_desmembramento_s=0.0)).rota(a.pmi, a.pjf, comboio())
    r1 = Roteador(grafo2, Parametros(custo_desmembramento_s=3600.0)).rota(a.pmi, a.pjf, comboio())
    assert r0.nos == r1.nos          # só há um caminho aqui; o parâmetro só muda a escolha entre alternativas


def test_pontos_de_desmembramento_fica_para_depois(grafo2):
    r = Roteador(grafo2)
    with pytest.raises(NotImplementedError):
        r.pontos_de_desmembramento(None, None)
