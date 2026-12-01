"""Etapa 8: coordenação por empresa (troca de chatas), janela W (ETA do parceiro) e comparação com/sem coordenação.

Dois comboios da MESMA empresa, em sentidos opostos, que desmembram na mesma estrutura (só em estruturas com ponto de
espera: eclusa, ponte, canal): 2 x Duplo-Tietê passam de 6 para 4 passagens. Frota-padrão do usuário."""
import pytest

from htp import (Parametros, Roteador, comboio_padrao, criar_contexto, executar_rota)
from htp.eclusa import GeometriaEclusa, GeometriaTravessia
from htp.simulacao import tempo_de_percurso_s

T_AM = 120.0


def duplo(nome, empresa="EmpA"):
    return comboio_padrao(nome, empresa, linhas=2, chatas_por_linha=2)


def rodar(g, itens, coordenacao=True, janela_s=None):
    """itens: (comboio, origem, destino, atraso_s)."""
    p = Parametros(coordenacao_ativa=coordenacao)
    if janela_s is not None:
        p.janela_coordenacao_s = janela_s
    ctx = criar_contexto(g, p)
    rotas = {}
    for c, o, d, atraso in itens:
        rotas[c.id] = Roteador(g, p).rota(o, d, c)
        def lancar(c=c, rota=rotas[c.id], atraso=atraso):
            yield ctx.env.timeout(atraso)
            yield from executar_rota(ctx.env, c, rota, ctx)
        ctx.env.process(lancar())
    ctx.env.run()
    return ctx, rotas


def ev(ctx, tipo, cid=None):
    return [e for e in ctx.log.do_tipo(tipo) if cid in (None, e.comboio_id)]


def lock(g, eid="EST22"):
    geo = GeometriaEclusa(g, eid)
    return geo.pontas["jusante"], geo.pontas["montante"]


def ponte(g, eid="EST29"):
    geo = GeometriaTravessia(g, eid)
    return geo.pontas["jusante"], geo.pontas["montante"]


# ------------------------------------------------------------------------------------------ eclusa
def test_sem_coordenacao_sao_6_eclusagens(grafo):
    jus, mon = lock(grafo)
    ctx, _ = rodar(grafo, [(duplo("U"), jus, mon, 0), (duplo("D"), mon, jus, 0)], coordenacao=False)
    assert len(ev(ctx, "inicio_eclusagem")) == 6 and ev(ctx, "pareamento") == []


def test_com_coordenacao_sao_4_eclusagens_alternadas(grafo):
    jus, mon = lock(grafo)
    U, D = duplo("U"), duplo("D")
    ctx, rotas = rodar(grafo, [(U, jus, mon, 0), (D, mon, jus, 0)])
    ini = ev(ctx, "inicio_eclusagem")
    assert len(ini) == 4
    assert [e.detalhes["de"] for e in ini] == ["jusante", "montante", "jusante", "montante"]      # sobe, desce, sobe, desce
    assert [e.detalhes["carga_de"] for e in ini] == ["U", "D", "U", "D"]                           # o empurrador de U leva a chata de D
    assert [e.comboio_id for e in ini] == ["U", "U", "U", "D"]                                     # D só faz a última
    assert all(not e.detalhes["retorno_vazio"] for e in ini)                                       # nenhuma volta vazia
    par = ev(ctx, "pareamento")[0]
    assert par.detalhes["passagens_com_coordenacao"] == 4 and par.detalhes["passagens_sem"] == 6
    assert ctx.eclusas["EST22"].ciclos == 4
    # cada comboio termina na saída da sua rota
    assert U.posicao_no == rotas["U"].nos[-1] and D.posicao_no == rotas["D"].nos[-1]


def test_coordenar_encurta_o_tempo_e_a_eclusa_e_segurada_pelo_par(grafo):
    jus, mon = lock(grafo)
    sem, _ = rodar(grafo, [(duplo("U"), jus, mon, 0), (duplo("D"), mon, jus, 0)], coordenacao=False)
    com, _ = rodar(grafo, [(duplo("U"), jus, mon, 0), (duplo("D"), mon, jus, 0)], coordenacao=True)
    assert com.env.now < sem.env.now
    # um terceiro comboio só é autorizado quando o par inteiro libera a eclusa
    C = comboio_padrao("C", "OutraEmpresa", linhas=1)
    ctx, _ = rodar(grafo, [(duplo("U"), jus, mon, 0), (duplo("D"), mon, jus, 0), (C, jus, mon, 600)])
    lib = ev(ctx, "liberou_eclusa", "U")[0].t
    assert ev(ctx, "autorizado", "C")[0].t == pytest.approx(lib)


def test_amarracoes_somam_4_por_comboio_como_sem_coordenacao(grafo):
    jus, mon = lock(grafo)
    com, _ = rodar(grafo, [(duplo("U"), jus, mon, 0), (duplo("D"), mon, jus, 0)])
    sem, _ = rodar(grafo, [(duplo("U"), jus, mon, 0), (duplo("D"), mon, jus, 0)], coordenacao=False)
    n = lambda ctx: sum(e.detalhes["operacoes"] for e in ev(ctx, "amarracao_desmembramento"))
    assert n(sem) == 8 and n(com) == 8                                   # 4(k-1) por comboio, k = 2


def test_empresas_diferentes_nao_coordenam(grafo):
    jus, mon = lock(grafo)
    ctx, _ = rodar(grafo, [(duplo("U", "EmpA"), jus, mon, 0), (duplo("D", "EmpB"), mon, jus, 0)])
    assert ev(ctx, "pareamento") == [] and len(ev(ctx, "inicio_eclusagem")) == 6


def test_mesmo_sentido_nao_coordena(grafo):
    jus, mon = lock(grafo)
    ctx, _ = rodar(grafo, [(duplo("U"), jus, mon, 0), (duplo("V"), jus, mon, 0)])
    assert ev(ctx, "pareamento") == [] and len(ev(ctx, "inicio_eclusagem")) == 6


def test_quem_passa_inteiro_nao_coordena(grafo):
    jus, mon = lock(grafo)
    ctx, _ = rodar(grafo, [(duplo("U"), jus, mon, 0), (comboio_padrao("S", "EmpA", linhas=1), mon, jus, 0)])
    assert ev(ctx, "pareamento") == [] and len(ev(ctx, "inicio_eclusagem")) == 4          # 3 de U + 1 de S


def test_quantidades_diferentes_de_grupos_economizam_2_min_2(grafo):
    """U com 2 grupos e D com 3 (3 linhas x 2 chatas): 2*max = 6 passagens em vez de 3 + 5 = 8, uma delas vazia."""
    jus, mon = lock(grafo)
    U, D = duplo("U"), comboio_padrao("D", "EmpA", linhas=3, chatas_por_linha=2)
    ctx, rotas = rodar(grafo, [(U, jus, mon, 0), (D, mon, jus, 0)])
    ini = ev(ctx, "inicio_eclusagem")
    par = ev(ctx, "pareamento")[0]
    assert par.detalhes["passagens_sem"] == 8 and len(ini) == 6
    assert [e.detalhes["de"] for e in ini] == ["jusante", "montante"] * 3
    assert sum(e.detalhes["retorno_vazio"] for e in ini) == 1
    assert sorted(e.detalhes["carga_de"] for e in ini if e.detalhes["carga_de"]) == ["D", "D", "D", "U", "U"]
    assert U.posicao_no == rotas["U"].nos[-1] and D.posicao_no == rotas["D"].nos[-1]


def test_coordenacao_desligada_e_o_cenario_base(grafo):
    jus, mon = lock(grafo)
    a, _ = rodar(grafo, [(duplo("U"), jus, mon, 0), (duplo("D"), mon, jus, 0)], coordenacao=False)
    b, _ = rodar(grafo, [(duplo("U"), jus, mon, 0), (duplo("D"), mon, jus, 0)], coordenacao=False)
    assert a.env.now == pytest.approx(b.env.now) and len(a.log.eventos) == len(b.log.eventos)    # mesma "semente": igual


# ------------------------------------------------------------------------------------------ janela W (ETA do parceiro)
def _origem_a_minutos(g, destino_no, minutos):
    """Nó, rio acima do lado montante da eclusa de Bariri, a ~`minutos` (ritmo do comboio carregado) da entrada."""
    cam = Roteador(g).rota("PCM10", destino_no, comboio_padrao("X", linhas=1))          # PCM10 = km 141,8 (Bariri)
    acum, nos = 0.0, cam.nos
    c = comboio_padrao("X", linhas=1)
    for i in range(len(nos) - 1, 0, -1):                                                # da entrada para trás
        acum += tempo_de_percurso_s(criar_contexto(g), c, [nos[i - 1], nos[i]])
        if acum >= minutos * 60:
            return nos[i - 1]
    return nos[0]


def test_parceiro_a_caminho_dentro_da_janela_e_esperado(grafo):
    jus, mon = lock(grafo)
    x = _origem_a_minutos(grafo, mon, 30)
    U, D = duplo("U"), duplo("D")
    ctx, _ = rodar(grafo, [(U, jus, mon, 0), (D, x, jus, 0)], janela_s=50 * 60)
    esp = ev(ctx, "espera_parceiro", "U")[0]
    assert 0 < esp.detalhes["eta_parceiro_s"] <= 50 * 60
    par = ev(ctx, "pareamento")[0]
    assert par.detalhes["lider"] == "U" and par.detalhes["seguidor"] == "D"
    assert len(ev(ctx, "inicio_eclusagem")) == 4
    assert ev(ctx, "autorizado", "U")[0].t >= par.t - 1e-9                    # só pede a eclusa depois de parear


def test_parceiro_fora_da_janela_nao_e_esperado(grafo):
    jus, mon = lock(grafo)
    x = _origem_a_minutos(grafo, mon, 110)                                     # ETA ~ 110 min
    ctx, _ = rodar(grafo, [(duplo("U"), jus, mon, 0), (duplo("D"), x, jus, 0)], janela_s=50 * 60)
    assert ev(ctx, "espera_parceiro") == [] and ev(ctx, "pareamento") == []
    assert len(ev(ctx, "inicio_eclusagem")) == 6


def test_janela_e_parametro_e_larga_o_bastante_espera(grafo):
    jus, mon = lock(grafo)
    x = _origem_a_minutos(grafo, mon, 110)
    ctx, _ = rodar(grafo, [(duplo("U"), jus, mon, 0), (duplo("D"), x, jus, 0)], janela_s=150 * 60)
    assert ev(ctx, "pareamento") and len(ev(ctx, "inicio_eclusagem")) == 4


def test_se_o_parceiro_nao_chega_na_janela_segue_o_procedimento_normal(grafo):
    """ETA estimado cabe na janela, mas o parceiro demora mais (fila, redução de velocidade): ninguém fica preso."""
    jus, mon = lock(grafo)
    x = _origem_a_minutos(grafo, mon, 30)
    U, D = duplo("U"), duplo("D")
    ctx, _ = rodar(grafo, [(U, jus, mon, 0), (D, x, jus, 0)], janela_s=10 * 60)      # janela curta demais para o ETA
    assert ev(ctx, "espera_parceiro") == [] and len(ev(ctx, "inicio_eclusagem")) == 6


# ------------------------------------------------------------------------------------------ ponte
def test_coordenacao_na_ponte(grafo):
    jus, mon = ponte(grafo)
    sem, _ = rodar(grafo, [(duplo("U"), jus, mon, 0), (duplo("D"), mon, jus, 0)], coordenacao=False)
    com, _ = rodar(grafo, [(duplo("U"), jus, mon, 0), (duplo("D"), mon, jus, 0)])
    assert len(ev(sem, "inicio_travessia")) == 6 and len(ev(com, "inicio_travessia")) == 4
    assert [e.detalhes["carga_de"] for e in ev(com, "inicio_travessia")] == ["U", "D", "U", "D"]
    assert com.env.now < sem.env.now


# ------------------------------------------------------------------------------------------ robustez
def test_tres_comboios_terminam(grafo):
    jus, mon = lock(grafo)
    itens = [(duplo("U"), jus, mon, 0), (duplo("D"), mon, jus, 0), (duplo("E"), mon, jus, 0)]
    ctx, rotas = rodar(grafo, itens)
    assert len(ev(ctx, "pareamento")) == 1                    # U pareia com D; E segue normalmente
    assert len(ev(ctx, "inicio_eclusagem")) == 4 + 3
    assert ctx.eclusas["EST22"]._principal_ocupado == {"montante": False, "jusante": False}
