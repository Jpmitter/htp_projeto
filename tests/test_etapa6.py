"""Etapa 6: ponte e canal (passagem exclusiva, fila, esperas, desmembramento) e a rota completa São Simão -> Pederneiras.

Velocidades: as do gpkg (pontes 3,88 nós; canal de Bariri sem limite fixado => velocidade do comboio)."""
import pytest

from htp import (Parametros, Roteador, carregar_grafo, comboio_padrao, criar_contexto, executar_rota)
from htp.eclusa import GeometriaEclusa, GeometriaTravessia
from htp.modelos import TipoSegmento
from htp.velocidade import NO_PARA_MS

V_PONTE_CAR = 2.91 * NO_PARA_MS
V_PONTE_VAZ = 3.88 * NO_PARA_MS
V_CARREGADO = (10 / 1.852) * NO_PARA_MS
T_AM = 120.0


def ids_travessias(grafo):
    return [e.id for e in grafo.estruturas.values() if e.tipo in (TipoSegmento.PONTE, TipoSegmento.CANAL)]


def rota_travessia(grafo, eid, comboio, subindo=True):
    geo = GeometriaTravessia(grafo, eid)
    a, b = ("jusante", "montante") if subindo else ("montante", "jusante")
    r = Roteador(grafo).rota(geo.pontas[a], geo.pontas[b], comboio)
    assert [s.estrutura_id for s in r.segmentos] == [eid]
    return r


def rodar(grafo, itens, params=None):
    ctx = criar_contexto(grafo, params)
    for c, r, atraso in itens:
        def lancar(c=c, r=r, atraso=atraso):
            yield ctx.env.timeout(atraso)
            yield from executar_rota(ctx.env, c, r, ctx)
        ctx.env.process(lancar())
    ctx.env.run()
    return ctx


def ev(ctx, tipo, comboio_id=None):
    return [e for e in ctx.log.do_tipo(tipo) if comboio_id in (None, e.comboio_id)]


# ------------------------------------------------------------------------------------------ geometria
def test_geometria_de_todas_as_pontes_e_canais(grafo):
    ids = ids_travessias(grafo)
    assert len(ids) == 24                                  # 22 pontes + 2 canais
    for eid in ids:
        geo = GeometriaTravessia(grafo, eid)
        for lado in ("montante", "jusante"):
            assert geo.esperas[lado], (eid, lado)
        # o principal de cada lado é o par de esperas mais próximo entre si
        par = geo.distancia(geo.esperas["montante"][0], geo.esperas["jusante"][0])
        assert all(geo.distancia(m, j) >= par - 1e-9 for m in geo.esperas["montante"] for j in geo.esperas["jusante"])


# ------------------------------------------------------------------------------------------ ponte
def test_ponte_inteira_so_deslocamento_na_velocidade_do_gpkg(grafo):
    c = comboio_padrao("A", linhas=1)                       # 1 x 2 carregado: cabe inteiro (limite 2,91 nós)
    r = rota_travessia(grafo, "EST34", c)
    ctx = rodar(grafo, [(c, r, 0)])
    geo = GeometriaTravessia(grafo, "EST34")
    assert ev(ctx, "chegada_espera") == []                  # sem fila e sem desmembrar: vai direto
    assert ctx.env.now == pytest.approx(geo.distancia(geo.pontas["jusante"], geo.pontas["montante"]) / V_PONTE_CAR, rel=1e-9)
    assert all(e.detalhes["vel_nos"] == 2.91 and e.detalhes["limitada_por"] == "norma" for e in ev(ctx, "percurso_arco"))
    # libera a ponte ao passar pelo ponto de espera principal do lado de saída
    lib = ev(ctx, "liberou_travessia")[0].t
    assert lib == pytest.approx(geo.distancia(geo.pontas["jusante"], geo.esperas["montante"][0]) / V_PONTE_CAR, rel=1e-9)
    assert lib < ctx.env.now

    # Comboio vazio passa a 3,88 nós
    c_vaz = comboio_padrao("B", linhas=1, carregado=False)
    r_vaz = Roteador(grafo).rota(geo.pontas["jusante"], geo.pontas["montante"], c_vaz, carregado=False)
    ctx_vaz = rodar(grafo, [(c_vaz, r_vaz, 0)])
    assert ctx_vaz.env.now == pytest.approx(geo.distancia(geo.pontas["jusante"], geo.pontas["montante"]) / V_PONTE_VAZ, rel=1e-9)
    assert all(e.detalhes["vel_nos"] == 3.88 and e.detalhes["limitada_por"] == "norma" for e in ev(ctx_vaz, "percurso_arco"))


def test_passagem_exclusiva_e_fila_com_amarracao(grafo):
    a, b = comboio_padrao("A", linhas=1), comboio_padrao("B", linhas=1)
    ctx = rodar(grafo, [(a, rota_travessia(grafo, "EST34", a), 0), (b, rota_travessia(grafo, "EST34", b), 60)])
    geo = GeometriaTravessia(grafo, "EST34")
    esp = ev(ctx, "chegada_espera", "B")[0]
    assert esp.detalhes["no"] == geo.esperas["jusante"][0] and esp.detalhes["motivo"] == "travessia_ocupada"
    am = ev(ctx, "amarracao_fila", "B")[0]
    assert am.detalhes["duracao_s"] == T_AM and am.detalhes["no"] == esp.detalhes["no"]
    assert ev(ctx, "autorizado", "B")[0].t == pytest.approx(ev(ctx, "liberou_travessia", "A")[0].t)
    assert ev(ctx, "autorizado", "B")[0].detalhes["espera_fila_s"] > 0


def test_sentidos_opostos_tambem_se_excluem(grafo):
    a, b = comboio_padrao("A", linhas=1), comboio_padrao("B", linhas=1)
    ctx = rodar(grafo, [(a, rota_travessia(grafo, "EST34", a, True), 0), (b, rota_travessia(grafo, "EST34", b, False), 30)])
    assert ev(ctx, "chegada_espera", "B")[0].detalhes["lado"] == "montante"
    assert ev(ctx, "autorizado", "B")[0].t == pytest.approx(ev(ctx, "liberou_travessia", "A")[0].t)


def test_duplo_tiete_desmembra_na_ponte(grafo):
    c = comboio_padrao("A")                                 # 2 x 2: boca 21,34 m > 11 m da ponte SP333
    r = rota_travessia(grafo, "EST29", c)
    assert r.segmentos_a_desmembrar() == [0]
    ctx = rodar(grafo, [(c, r, 0)])
    geo = GeometriaTravessia(grafo, "EST29")
    ini = ev(ctx, "inicio_travessia")
    assert [e.detalhes["retorno_vazio"] for e in ini] == [False, True, False]
    am = ev(ctx, "amarracao_desmembramento")
    assert sum(e.detalhes["operacoes"] for e in am) == 4 and sum(e.detalhes["duracao_s"] for e in am) == 4 * T_AM
    s_, o_ = geo.esperas["jusante"][0], geo.esperas["montante"][0]
    d_car = (geo.distancia(geo.pontas["jusante"], s_) + 2 * geo.distancia(s_, o_)
             + geo.distancia(o_, geo.pontas["montante"]))
    d_vaz = geo.distancia(o_, s_)                           # retorno escoteiro a 3,88 nós
    assert ctx.env.now == pytest.approx(d_car / V_PONTE_CAR + d_vaz / V_PONTE_VAZ + 4 * T_AM, rel=1e-9)
    assert ev(ctx, "reagrupa")[0].t == pytest.approx(ev(ctx, "liberou_travessia")[0].t)


def test_amarracao_e_parametro_da_planilha(grafo):
    c = comboio_padrao("A")
    r = rota_travessia(grafo, "EST29", c)
    t = lambda s: rodar(grafo, [(comboio_padrao("A"), r, 0)], Parametros(amarracao_espera_s=s)).env.now
    assert t(300) - t(0) == pytest.approx(4 * 300)


def test_ponte_br487_so_desmembra_subindo(grafo, caminho_gpkg):
    """Largura máxima de 11 m SUBINDO (Sentido_Correnteza no gpkg v11); descendo vale a formação normal (22 m)."""
    g = carregar_grafo(caminho_gpkg)
    c = comboio_padrao("A", linhas=2, chatas_por_linha=1)     # 77,9 x 21,3 m: cabe nos 97,5 x 22 m (só a boca restringe)
    sobe = rodar(g, [(c, rota_travessia(g, "EST77", c, subindo=True), 0)])
    c2 = comboio_padrao("B", linhas=2, chatas_por_linha=1)
    desce = rodar(g, [(c2, rota_travessia(g, "EST77", c2, subindo=False), 0)])
    assert len(sobe.log.do_tipo("desmembra")) == 1 and len(sobe.log.do_tipo("passagem_inteira")) == 0
    assert len(desce.log.do_tipo("passagem_inteira")) == 1 and len(desce.log.do_tipo("desmembra")) == 0


# ------------------------------------------------------------------------------------------ canal
def test_canal_sem_velocidade_no_gpkg_usa_a_do_comboio(grafo):
    c = comboio_padrao("A", linhas=1)
    r = rota_travessia(grafo, "EST24", c)
    ctx = rodar(grafo, [(c, r, 0)])
    geo = GeometriaTravessia(grafo, "EST24")
    assert ctx.env.now == pytest.approx(geo.distancia(geo.pontas["jusante"], geo.pontas["montante"]) / V_CARREGADO, rel=1e-9)
    arcos = ev(ctx, "percurso_arco")
    assert all(e.detalhes["limitada_por"] == "comboio" and e.detalhes["velocidade_assumida"] for e in arcos)
    assert all(e.detalhes["zona_critica_id"] == "ZC08" for e in arcos)          # registrado; janelas na etapa 7


def test_canal_nao_tem_cruzamento(grafo):
    a, b = comboio_padrao("A", linhas=1), comboio_padrao("B", linhas=1)
    ctx = rodar(grafo, [(a, rota_travessia(grafo, "EST24", a, True), 0), (b, rota_travessia(grafo, "EST24", b, False), 600)])
    assert ev(ctx, "autorizado", "B")[0].t == pytest.approx(ev(ctx, "liberou_travessia", "A")[0].t)


# ------------------------------------------------------------------------------------------ eclusa: amarração na fila
def test_comboio_na_fila_da_eclusa_tambem_amarra(grafo):
    a, b = comboio_padrao("A", linhas=1), comboio_padrao("B", linhas=1)
    geo = GeometriaEclusa(grafo, "EST22")
    rota = lambda c: Roteador(grafo).rota(geo.pontas["jusante"], geo.pontas["montante"], c)
    ctx = rodar(grafo, [(a, rota(a), 0), (b, rota(b), 60)])
    am = ev(ctx, "amarracao_fila", "B")
    assert len(am) == 1 and am[0].detalhes["duracao_s"] == T_AM and am[0].detalhes["no"] == geo.esperas["jusante"][0]
    assert ev(ctx, "amarracao_fila", "A") == []                              # A passou direto


# ------------------------------------------------------------------------------------------ rota completa
def _rota_miolo(grafo, comboio):
    nos = {n: next(x for e in grafo.terminais().values() if n in (e.nome or "") for x in e.nos
                   if grafo.nos[x].tipo == "Terminal") for n in ("LDC Sao Simao", "LDC Pederneiras")}
    r = Roteador(grafo).rota(nos["LDC Sao Simao"], nos["LDC Pederneiras"], comboio)
    return Roteador(grafo).rota(r.segmentos[0].nos[-1], r.segmentos[-1].nos[0], comboio)    # sem os terminais (etapa 9)


def test_rota_completa_sao_simao_pederneiras_sem_terminais(grafo):
    c = comboio_padrao("C1")
    miolo = _rota_miolo(grafo, c)
    ctx = rodar(grafo, [(c, miolo, 0)])
    estruturas = [s.estrutura_id for s in miolo.segmentos if s.estrutura_id]
    assert len(estruturas) == 15 and c.posicao_no == miolo.nos[-1]
    desm = [e.local for e in ev(ctx, "desmembra")]
    assert sorted(desm) == ["EST22", "EST28", "EST29", "EST33", "EST34", "EST36"]       # 4 eclusas + 2 pontes
    assert len(ev(ctx, "passagem_inteira")) == 9
    assert len(ev(ctx, "inicio_eclusagem")) == 4 * 3                                   # 4 eclusas x 3 eclusagens
    assert len(ev(ctx, "autorizado")) == 15 and len(ev(ctx, "reagrupa")) == 6
    ts = [e.t for e in ctx.log.eventos]
    assert ts == sorted(ts)
    assert 80 * 3600 < ctx.env.now < 95 * 3600                                          # ~86 h para ~651 km carregado
    # todos os eventos de percurso carregam a regra do PDF e a base normativa
    assert all(e.detalhes["id_regra_npcf"] for e in ev(ctx, "percurso_arco"))
    # determinístico
    c2 = comboio_padrao("C1")
    assert rodar(grafo, [(c2, _rota_miolo(grafo, c2), 0)]).env.now == pytest.approx(ctx.env.now)
