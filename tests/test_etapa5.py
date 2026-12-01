"""Etapa 5 (revisada): eclusa com fila, nível da câmara, pontos de espera, 2 câmaras como uma e desmembramento.

Regras definidas com o usuário (ver eclusa.py). Velocidades dos arcos da eclusa: as do gpkg (4 nós).
Frota: comboio-padrão (dimensões do usuário). Tempos de enchimento: valores iniciais da planilha (1 min/m)."""
import pytest

from htp import (ConfigEclusa, GeometriaEclusa, Parametros, PoliticaEclusagem, Roteador, comboio_padrao,
                 config_eclusas_padrao, criar_contexto, executar_rota)
from htp.modelos import TipoSegmento
from htp.velocidade import NO_PARA_MS

V = 4.0 * NO_PARA_MS            # m/s nos arcos da eclusa (limite do gpkg)
P = Parametros()
CICLO_POR_CAMARA = 300 + 300 + 120 + 120          # portões 5+5 min e amarrações 2+2 min, em s (por câmara física)


def ids_eclusas(grafo):
    return [e.id for e in grafo.estruturas.values() if e.camaras]


def rota_eclusa(grafo, eid, comboio, subindo=True):
    geo = GeometriaEclusa(grafo, eid)
    a, b = ("jusante", "montante") if subindo else ("montante", "jusante")
    r = Roteador(grafo).rota(geo.pontas[a], geo.pontas[b], comboio)
    assert [s.tipo for s in r.segmentos] == [TipoSegmento.ECLUSA]
    return r


def rodar(grafo, itens, params=None, politica=None, config=None):
    """itens: lista de (comboio, rota, atraso_s)."""
    ctx = criar_contexto(grafo, params, politica, config)
    for c, r, atraso in itens:
        def lancar(c=c, r=r, atraso=atraso):
            yield ctx.env.timeout(atraso)
            yield from executar_rota(ctx.env, c, r, ctx)
        ctx.env.process(lancar())
    ctx.env.run()
    return ctx


def ev(ctx, tipo, comboio_id=None):
    return [e for e in ctx.log.do_tipo(tipo) if comboio_id in (None, e.comboio_id)]


# ------------------------------------------------------------------------------------------ geometria e ciclo
def test_geometria_das_8_eclusas(grafo):
    for eid in ids_eclusas(grafo):
        geo = GeometriaEclusa(grafo, eid)
        for lado in ("montante", "jusante"):
            assert geo.esperas[lado], (eid, lado)
            dist = [geo.distancia(geo.cam[lado], e) for e in geo.esperas[lado]]
            assert dist == sorted(dist) and geo.d_esp[lado] == dist[0]        # principal = o mais próximo da câmara
        assert grafo.nos[geo.pontas["montante"]].direcao == "Montante"


def test_ciclo_na_camara_e_tempo_digitado(grafo):
    ctx = criar_contexto(grafo)
    assert ctx.eclusa("EST22").ciclo_s == 10 * 60 + CICLO_POR_CAMARA                         # Bariri (v11): 10 + 14 = 24 min
    assert ctx.eclusa("EST36").ciclo_s == pytest.approx((10 + 10) * 60 + 2 * CICLO_POR_CAMARA)   # Nova Avanhandava (2 câmaras): 48 min
    cfg = config_eclusas_padrao(grafo)
    cfg["EST22"] = ConfigEclusa("EST22", 25 * 60, 10 * 60, "jusante")                        # sobrescrita programática
    assert criar_contexto(grafo, config_eclusas=cfg).eclusa("EST22").ciclo_s == 25 * 60 + CICLO_POR_CAMARA


# ------------------------------------------------------------------------------------------ passagem inteira
def test_passagem_inteira_vai_direto_sem_ponto_de_espera(grafo):
    c = comboio_padrao("A", linhas=1)
    r = rota_eclusa(grafo, "EST22", c)
    ctx = rodar(grafo, [(c, r, 0)])
    geo = GeometriaEclusa(grafo, "EST22")
    assert ev(ctx, "chegada_espera") == []
    d = (geo.distancia(geo.pontas["jusante"], geo.cam["jusante"]) + geo.distancia(geo.cam["jusante"], geo.cam["montante"])
         + geo.distancia(geo.cam["montante"], geo.pontas["montante"]))
    assert ctx.env.now == pytest.approx(d / V + 10 * 60 + CICLO_POR_CAMARA, rel=1e-6)
    assert all(e.detalhes["vel_nos"] == 4.0 and e.detalhes["limitada_por"] == "norma"
               for e in ev(ctx, "percurso_arco"))
    # libera a eclusa ao passar pelo ponto de espera principal do lado de saída
    lib = ev(ctx, "liberou_eclusa")[0].t
    fim = ev(ctx, "fim_eclusagem")[0].t
    assert lib == pytest.approx(fim + (geo.distancia(geo.cam["jusante"], geo.cam["montante"]) + geo.d_esp["montante"]) / V)
    assert ctx.eclusas["EST22"].nivel == "montante"


def test_duas_camaras_sao_uma_em_termos_de_logica(grafo):
    c = comboio_padrao("A", linhas=1)
    r = rota_eclusa(grafo, "EST36", c)
    ctx = rodar(grafo, [(c, r, 0)])
    assert len(ev(ctx, "inicio_eclusagem")) == 1                              # 1 ciclo, 1 fila
    geo = GeometriaEclusa(grafo, "EST36")
    d = geo.distancia(geo.pontas["jusante"], geo.pontas["montante"])
    assert ctx.env.now == pytest.approx(d / V + (10 + 10) * 60 + 2 * CICLO_POR_CAMARA, rel=1e-6)


# ------------------------------------------------------------------------------------------ fila e esperas
def test_fila_so_libera_quando_o_comboio_sai_da_eclusa(grafo):
    a, b = comboio_padrao("A", linhas=1), comboio_padrao("B", linhas=1)
    ctx = rodar(grafo, [(a, rota_eclusa(grafo, "EST22", a), 0), (b, rota_eclusa(grafo, "EST22", b), 60)])
    geo = GeometriaEclusa(grafo, "EST22")
    esp = ev(ctx, "chegada_espera", "B")[0]
    assert esp.detalhes["no"] == geo.esperas["jusante"][0] and esp.detalhes["motivo"] == "eclusa_ocupada"
    assert ev(ctx, "autorizado", "B")[0].t == pytest.approx(ev(ctx, "liberou_eclusa", "A")[0].t)
    assert ev(ctx, "autorizado", "B")[0].detalhes["espera_fila_s"] > 0
    assert ev(ctx, "autorizado", "A")[0].detalhes["espera_fila_s"] == 0


def test_principal_tem_capacidade_1_e_o_resto_e_ilimitado(grafo):
    cs = [comboio_padrao(n, linhas=1) for n in "ABCD"]
    ctx = rodar(grafo, [(c, rota_eclusa(grafo, "EST22", c), 30 * i) for i, c in enumerate(cs)])
    geo = GeometriaEclusa(grafo, "EST22")
    nos = {e.comboio_id: e.detalhes["no"] for e in ev(ctx, "chegada_espera")}
    assert "A" not in nos                                                         # A passou direto
    assert nos["B"] == geo.esperas["jusante"][0]                                  # principal
    assert nos["C"] == nos["D"] == geo.esperas["jusante"][1]                      # excedente: secundário
    assert [e.comboio_id for e in ev(ctx, "inicio_eclusagem")] == ["A", "B", "C", "D"]


def test_politica_e_plugavel(grafo):
    class Ultimo(PoliticaEclusagem):
        def escolher(self, fila, eclusa):
            return fila[-1]
    cs = [comboio_padrao(n, linhas=1) for n in "ABC"]
    ordem = lambda pol: [e.comboio_id for e in rodar(
        grafo, [(c, rota_eclusa(grafo, "EST22", c), 10 * i) for i, c in enumerate(cs)],
        politica=pol).log.do_tipo("inicio_eclusagem")]
    from htp import PoliticaFIFO
    assert ordem(PoliticaFIFO()) == ["A", "B", "C"]
    assert ordem(Ultimo()) == ["A", "C", "B"]


# ------------------------------------------------------------------------------------------ nível da câmara
def _dois_no_mesmo_sentido(grafo, repos_s):
    cfg = config_eclusas_padrao(grafo)
    cfg["EST22"] = ConfigEclusa("EST22", 24 * 60, repos_s, "jusante")
    a, b = comboio_padrao("A", linhas=1), comboio_padrao("B", linhas=1)
    return rodar(grafo, [(a, rota_eclusa(grafo, "EST22", a), 0), (b, rota_eclusa(grafo, "EST22", b), 60)], config=cfg)


def test_reposicionamento_em_paralelo_com_a_aproximacao(grafo):
    geo = GeometriaEclusa(grafo, "EST22")
    aprox = geo.d_esp["jusante"] / V                        # espera principal -> câmara (~28 min)
    for repos in (60, 7200):
        ctx = _dois_no_mesmo_sentido(grafo, repos)
        aut = ev(ctx, "autorizado", "B")[0].t
        ini = [e for e in ev(ctx, "inicio_eclusagem", "B")][0].t
        rep = ev(ctx, "inicio_reposicionamento", "B")[0]
        assert rep.t == pytest.approx(aut) and rep.detalhes["de"] == "montante" and rep.detalhes["para"] == "jusante"
        assert ini - aut == pytest.approx(max(repos, aprox), rel=1e-6)     # o maior dos dois: não soma


def test_sem_reposicionamento_se_a_camara_ja_esta_no_nivel(grafo):
    a, b = comboio_padrao("A", linhas=1), comboio_padrao("B", linhas=1)
    ctx = rodar(grafo, [(a, rota_eclusa(grafo, "EST22", a, True), 0), (b, rota_eclusa(grafo, "EST22", b, False), 60)])
    assert ev(ctx, "inicio_reposicionamento") == []          # A termina a montante; B desce a partir de montante


# ------------------------------------------------------------------------------------------ desmembramento
def test_duplo_tiete_desmembra_e_segura_a_eclusa_ate_sair(grafo):
    a, c = comboio_padrao("A"), comboio_padrao("C", linhas=1)
    ctx = rodar(grafo, [(a, rota_eclusa(grafo, "EST22", a), 0), (c, rota_eclusa(grafo, "EST22", c), 1)])
    geo = GeometriaEclusa(grafo, "EST22")
    ini = ev(ctx, "inicio_eclusagem", "A")
    assert [e.detalhes["retorno_vazio"] for e in ini] == [False, True, False]            # 2k-1 = 3 eclusagens
    assert [e.detalhes["de"] for e in ini] == ["jusante", "montante", "jusante"]
    am = ev(ctx, "amarracao_desmembramento", "A")
    assert sum(e.detalhes["operacoes"] for e in am) == 4                                   # 4(k-1), k = 2
    assert sum(e.detalhes["duracao_s"] for e in am) == 4 * 120                             # 2 min cada
    # C (que não desmembra) só é autorizado depois de A reagrupar e liberar a eclusa
    assert ev(ctx, "reagrupa", "A")[0].t == pytest.approx(ev(ctx, "liberou_eclusa", "A")[0].t)
    assert ev(ctx, "autorizado", "C")[0].t == pytest.approx(ev(ctx, "liberou_eclusa", "A")[0].t)
    # tempo total de A, perna a perna
    s, o = geo.cam["jusante"], geo.cam["montante"]
    no_s, no_o = geo.esperas["jusante"][0], geo.esperas["montante"][0]
    d = (geo.distancia(geo.pontas["jusante"], no_s) + geo.distancia(no_s, s) + geo.distancia(s, o) + geo.distancia(o, no_o)
         + geo.distancia(no_o, o) + geo.distancia(o, s) + geo.distancia(s, no_s)
         + geo.distancia(no_s, s) + geo.distancia(s, o) + geo.distancia(o, no_o) + geo.distancia(no_o, geo.pontas["montante"]))
    fim_a = [e.t for e in ev(ctx, "percurso_arco", "A")][-1]
    assert fim_a == pytest.approx(d / V + 3 * (10 * 60 + CICLO_POR_CAMARA) + 4 * 120, rel=1e-6)


def test_pontos_de_espera_do_desmembramento_sao_liberados(grafo):
    """Depois do desmembramento o principal volta a ficar livre: o comboio seguinte usa o mesmo nó."""
    a, b, c = comboio_padrao("A"), comboio_padrao("B"), comboio_padrao("C", linhas=1)
    ctx = rodar(grafo, [(a, rota_eclusa(grafo, "EST22", a), 0), (b, rota_eclusa(grafo, "EST22", b), 4000),
                        (c, rota_eclusa(grafo, "EST22", c), 6000)])
    geo = GeometriaEclusa(grafo, "EST22")
    assert ev(ctx, "chegada_espera", "A")[0].detalhes["no"] == geo.esperas["jusante"][0]
    assert ev(ctx, "chegada_espera", "B")[0].detalhes["no"] == geo.esperas["jusante"][1]   # A ainda ocupa o principal
    assert ev(ctx, "chegada_espera", "C")[0].detalhes["no"] == geo.esperas["jusante"][1]   # principal ainda ocupado
    assert ctx.eclusas["EST22"]._principal_ocupado == {"montante": False, "jusante": False}
