"""Etapa 3: velocidade efetiva e navegação (SimPy) em arcos sem estruturas.

Dimensões de chatas/empurradores aqui são FIXTURES de teste."""
import networkx as nx
import pytest

from htp import (Chata, Comboio, Empurrador, LimitesArco, Parametros, Roteador, criar_contexto, executar_rota,
                 velocidade_efetiva)
from htp.modelos import Dimensoes, TipoSegmento
from htp.parametros import KMH_PARA_NOS
from htp.velocidade import NO_PARA_MS


def comboio_pequeno(carregado=True, **emp):
    """Uma chata só (11 m x 60 m): cabe em qualquer arco, então não há desmembramento."""
    e = Empurrador("E1", "EmpA", 18.5, **emp)
    return Comboio("C1", e, [[Chata("c1", "EmpA", 60.0, 11.0, 2.0, calado_vazio_m=0.8)]], carregado=carregado)


# ---------------------------------------------------------------------------------------- parâmetros e velocidade
def test_parametros_de_velocidade_informados():
    p = Parametros()
    assert p.vel_carregado_nos == pytest.approx(10 * KMH_PARA_NOS) and p.vel_carregado_nos == pytest.approx(5.3996, abs=1e-3)
    assert p.vel_vazio_nos == 8.0 and p.vel_max_margem_nos == 10.0


def test_velocidade_menor_entre_comboio_norma_e_margem():
    p = Parametros()
    livre = LimitesArco("R", (Dimensoes(100, 10, None),))
    area_seg = LimitesArco("R", (Dimensoes(100, 10, None),), vel_max_nos=4.0)
    c = comboio_pequeno()
    v = velocidade_efetiva(c, livre, p)
    assert v.nos == pytest.approx(5.3996, abs=1e-3) and v.limitada_por == "comboio" and v.assumida
    v = velocidade_efetiva(c, area_seg, p)
    assert v.nos == 4.0 and v.limitada_por == "norma" and not v.assumida
    assert velocidade_efetiva(c, livre, p, carregado=False).nos == 8.0         # vazio
    rapido = comboio_pequeno(vel_vazio_nos=12.0)
    v = velocidade_efetiva(rapido, livre, p, carregado=False)
    assert v.nos == 10.0 and v.limitada_por == "margem"                        # teto de 10 nós


def test_empurrador_sobrescreve_velocidade_do_cenario():
    c = comboio_pequeno(vel_carregado_nos=6.0)
    assert velocidade_efetiva(c, LimitesArco("R", (Dimensoes(100, 10),)), Parametros()).nos == 6.0


# ---------------------------------------------------------------------------------------- navegação
def _cadeia_de_navegacao(grafo, min_arcos=6):
    """Dois nós ligados só por arcos SEM estrutura (navegação aberta), a >= min_arcos arcos de distância."""
    h = nx.Graph()
    for a in grafo.arcos.values():
        if not a.estrutura_id and a.nome not in grafo.arcos_calado_baixo:
            h.add_edge(a.pmi, a.pjf)
    for comp in nx.connected_components(h):
        sub = h.subgraph(comp)
        for n in sub.nodes:
            if sub.degree(n) == 1:
                dist = nx.single_source_shortest_path_length(sub, n)
                alvo = [m for m, d in dist.items() if d >= min_arcos and sub.degree(m) == 1]
                if alvo:
                    return n, alvo[0]
    pytest.skip("sem cadeia de navegação suficientemente longa")


def _rodar(grafo, comboio, origem, destino, carregado=None, params=None):
    ctx = criar_contexto(grafo, params)
    rota = ctx.roteador.rota(origem, destino, comboio, carregado)
    ctx.env.process(executar_rota(ctx.env, comboio, rota, ctx, carregado))
    ctx.env.run()
    return ctx, rota


def test_navegacao_soma_tempos_por_arco(grafo):
    orig, dest = _cadeia_de_navegacao(grafo)
    c = comboio_pequeno()
    ctx, rota = _rodar(grafo, c, orig, dest)
    assert all(s.tipo is TipoSegmento.NAVEGACAO for s in rota.segmentos)
    esperado = 0.0
    for u, v in zip(rota.nos, rota.nos[1:]):
        arco = grafo.arco_entre(u, v)
        vel = min(5.3996, arco.vel_max_nos or 99, 10.0) * NO_PARA_MS
        esperado += arco.extensao_m / vel
    assert ctx.env.now == pytest.approx(esperado, rel=1e-3)
    assert c.posicao_no == dest


def test_log_registra_regra_base_e_velocidade_assumida(grafo):
    orig, dest = _cadeia_de_navegacao(grafo)
    ctx, rota = _rodar(grafo, comboio_pequeno(), orig, dest)
    evs = ctx.log.do_tipo("percurso_arco")
    assert len(evs) == len(rota.nos) - 1
    assert [e.detalhes["de"] for e in evs] == rota.nos[:-1]
    for e in evs:
        arco = grafo.arcos[e.local]
        assert e.detalhes["id_regra_npcf"] == arco.id_regra
        assert e.detalhes["base_normativa"] == arco.base_normativa
        assert e.detalhes["velocidade_assumida"] == (arco.vel_max_nos is None)
    assert [e.t for e in evs] == sorted(e.t for e in evs)
    df = ctx.log.para_dataframe()
    assert {"t", "comboio_id", "id_regra_npcf", "base_normativa", "vel_nos"} <= set(df.columns)


def test_vazio_mais_rapido_que_carregado(grafo):
    orig, dest = _cadeia_de_navegacao(grafo)
    t_car = _rodar(grafo, comboio_pequeno(), orig, dest, carregado=True)[0].env.now
    t_vaz = _rodar(grafo, comboio_pequeno(), orig, dest, carregado=False)[0].env.now
    assert t_vaz < t_car
    assert t_car / t_vaz == pytest.approx(8.0 / 5.3996, rel=0.35)   # norma em alguns arcos reduz a diferença


def test_velocidade_da_norma_limita(grafo):
    """Arcos com Velocidade_max_nos (ex.: área de segurança, 4 nós) saem com a velocidade da norma."""
    arco = next(a for a in grafo.arcos.values() if a.vel_max_nos == 4.0 and not a.estrutura_id)
    ctx, _ = _rodar(grafo, comboio_pequeno(carregado=False), arco.pmi, arco.pjf)
    ev = ctx.log.do_tipo("percurso_arco")[0]
    assert ev.detalhes["vel_nos"] == 4.0 and ev.detalhes["limitada_por"] == "norma"
    assert not ev.detalhes["velocidade_assumida"]


def test_terminal_executa_ponta_a_ponta(grafo):
    """A partir da etapa 9, rotas de terminal a terminal executam sem NotImplementedError."""
    nos = {nome: next(n for e in grafo.terminais().values() if nome in (e.nome or "") for n in e.nos
                      if grafo.nos[n].tipo == "Terminal") for nome in ("LDC Sao Simao", "LDC Pederneiras")}
    c = comboio_pequeno()
    ctx, _ = _rodar(grafo, c, nos["LDC Sao Simao"], nos["LDC Pederneiras"])
    assert len(ctx.log.do_tipo("fim_operacao_terminal")) == 2
    assert not c.carregado and c.tonelagem_t == 0.0


def test_roteador_usa_a_mesma_velocidade_da_navegacao(grafo):
    """Tempo estimado pelo roteador (menor tempo) coincide com o simulado quando a rota é só navegação."""
    orig, dest = _cadeia_de_navegacao(grafo)
    p = Parametros()
    c = comboio_pequeno()
    ctx, rota = _rodar(grafo, c, orig, dest, params=p)
    from htp.limites import construir_limites
    t = sum(arco.extensao_m / velocidade_efetiva(c, construir_limites(arco), p).ms
            for arco in (grafo.arco_entre(u, v) for u, v in zip(rota.nos, rota.nos[1:])))
    assert ctx.env.now == pytest.approx(t, rel=1e-9)
