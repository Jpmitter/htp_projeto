"""Testes das 5 opções configuráveis na planilha (`Parametros`):
1. Políticas de fila (`politica_eclusa`, `politica_travessia`, `politica_terminal`);
2. Escopo da coordenação (`escopo_coordenacao`: `empresa` vs `global`);
3. Nível inicial das câmaras das eclusas (`eclusa_nivel_inicial`: `jusante` vs `montante`);
4. Regra de prioridade nas zonas críticas (`politica_zona_critica`);
5. Escolha de berço em terminais multi-berço (`politica_berco_terminal`: `ordem` vs `mais_proximo`).
"""
import pytest
from openpyxl import load_workbook

from htp import (ErroEntrada, GeometriaEclusa, GeometriaTerminal, Parametros, Roteador, carregar_entrada,
                 carregar_grafo, comboio_padrao, criar_contexto, criar_planilha_modelo, executar_rota,
                 operar_terminal, rodar_cenario)
from htp.eclusa import GeometriaTravessia
from htp.zonas import prioridade


def _editar(caminho, aba, chave_col, chave, col, valor):
    wb = load_workbook(caminho)
    ws = wb[aba]
    cab = [c.value for c in ws[1]]
    for row in ws.iter_rows(min_row=2):
        if row[cab.index(chave_col)].value == chave:
            row[cab.index(col)].value = valor
            break
    else:
        raise KeyError(chave)
    wb.save(caminho)


# ------------------------------------------------------------------------------------------ 1. Políticas de fila
def test_politica_eclusa_mesmo_nivel_evita_reposicionamento(grafo):
    """A entra subindo (termina em montante); enquanto A ocupa, B chega de jusante (t=10) e C de montante (t=20).
    Com `fifo`, B passa antes de C (reposiciona câmara); com `mesmo_nivel`, C passa antes de B (0 reposicionamentos extras)."""
    geo = GeometriaEclusa(grafo, "EST22")
    a = comboio_padrao("A", linhas=1)
    b = comboio_padrao("B", linhas=1)
    c = comboio_padrao("C", linhas=1)
    r_sobe = Roteador(grafo).rota(geo.pontas["jusante"], geo.pontas["montante"], a)
    r_desce = Roteador(grafo).rota(geo.pontas["montante"], geo.pontas["jusante"], c)

    ctx_fifo = rodar_cenario(grafo, [(a, r_sobe, 0), (b, r_sobe, 10), (c, r_desce, 20)],
                             Parametros(politica_eclusa="fifo", eclusa_nivel_inicial="jusante"))
    ctx_nivel = rodar_cenario(grafo, [(comboio_padrao("A", linhas=1), r_sobe, 0),
                                      (comboio_padrao("B", linhas=1), r_sobe, 10),
                                      (comboio_padrao("C", linhas=1), r_desce, 20)],
                              Parametros(politica_eclusa="mesmo_nivel", eclusa_nivel_inicial="jusante"))

    ordem_fifo = [e.comboio_id for e in ctx_fifo.log.do_tipo("autorizado")]
    ordem_nivel = [e.comboio_id for e in ctx_nivel.log.do_tipo("autorizado")]
    assert ordem_fifo == ["A", "B", "C"]
    assert ordem_nivel == ["A", "C", "B"]
    assert len(ctx_nivel.log.do_tipo("inicio_reposicionamento")) == 0
    assert len(ctx_fifo.log.do_tipo("inicio_reposicionamento")) > 0


def test_politica_travessia_descendo_primeiro_e_vazio_descendo(grafo):
    """Na ponte EST29: A ocupa primeiro; B chega subindo carregado (t=5); C chega descendo carregado (t=10);
    D chega subindo vazio (t=15).
    - `descendo_primeiro`: A -> C -> B -> D
    - `vazio_descendo`:    A -> D -> C -> B."""
    geo = GeometriaTravessia(grafo, "EST29")
    r_sub = Roteador(grafo).rota(geo.pontas["jusante"], geo.pontas["montante"], comboio_padrao("X", linhas=1))
    r_des = Roteador(grafo).rota(geo.pontas["montante"], geo.pontas["jusante"], comboio_padrao("X", linhas=1))

    def rodar_pol(pol):
        itens = [
            (comboio_padrao("A", linhas=1, carregado=True), r_sub, 0),
            (comboio_padrao("B", linhas=1, carregado=True), r_sub, 5),
            (comboio_padrao("C", linhas=1, carregado=True), r_des, 10),
            (comboio_padrao("D", linhas=1, carregado=False), r_sub, 15),
        ]
        ctx = rodar_cenario(grafo, itens, Parametros(politica_travessia=pol))
        return [e.comboio_id for e in ctx.log.do_tipo("autorizado")]

    assert rodar_pol("fifo") == ["A", "B", "C", "D"]
    assert rodar_pol("descendo_primeiro") == ["A", "C", "B", "D"]
    assert rodar_pol("vazio_descendo") == ["A", "D", "C", "B"]


def test_politica_terminal_descarregamento_primeiro(grafo):
    """Em terminal de 1 berço (EST74): A ocupa carregando; B entra na fila carregando (t=10) e C descarregando (t=20).
    Com `descarregamento_primeiro`, C é autorizado antes de B."""
    eid = "EST74"
    geo = GeometriaTerminal(grafo, eid)
    r_sai = Roteador(grafo).rota(geo.terminal, geo.integracao, comboio_padrao("X"))
    r_chega = Roteador(grafo).rota(geo.integracao, geo.terminal, comboio_padrao("X"))

    def ordem(pol):
        ctx = criar_contexto(grafo, Parametros(politica_terminal=pol))
        a = comboio_padrao("A")
        b = comboio_padrao("B")
        c = comboio_padrao("C")
        for ch in c.chatas():
            c.carregar_chata(ch)

        def p_a():
            yield from operar_terminal(ctx.env, a, r_sai.segmentos[0], ctx, operacao="carregamento")

        def p_b():
            yield ctx.env.timeout(10)
            yield from operar_terminal(ctx.env, b, r_sai.segmentos[0], ctx, operacao="carregamento")

        def p_c():
            yield ctx.env.timeout(20)
            yield from operar_terminal(ctx.env, c, r_chega.segmentos[0], ctx, operacao="descarregamento")

        ctx.env.process(p_a())
        ctx.env.process(p_b())
        ctx.env.process(p_c())
        ctx.env.run()
        return [e.comboio_id for e in ctx.log.do_tipo("autorizado_terminal")]

    assert ordem("fifo") == ["A", "B", "C"]
    assert ordem("descarregamento_primeiro") == ["A", "C", "B"]


# ------------------------------------------------------------------------------------------ 2. Escopo coordenação
def test_escopo_coordenacao_global_pareia_empresas_distintas(grafo):
    """Dois Duplo-Tietê de EMPRESAS DIFERENTES em sentidos opostos na EST22:
    - `escopo_coordenacao='empresa'`: 0 pareamentos (6 eclusagens);
    - `escopo_coordenacao='global'`:  1 pareamento (4 eclusagens)."""
    geo = GeometriaEclusa(grafo, "EST22")
    a = comboio_padrao("A", empresa="EmpA")
    b = comboio_padrao("B", empresa="EmpB")
    r_u = Roteador(grafo).rota(geo.pontas["jusante"], geo.pontas["montante"], a)
    r_d = Roteador(grafo).rota(geo.pontas["montante"], geo.pontas["jusante"], b)

    ctx_emp = rodar_cenario(grafo, [(a, r_u, 0), (b, r_d, 0)],
                            Parametros(coordenacao_ativa=True, escopo_coordenacao="empresa"))
    ctx_glob = rodar_cenario(grafo, [(comboio_padrao("A", empresa="EmpA"), r_u, 0),
                                     (comboio_padrao("B", empresa="EmpB"), r_d, 0)],
                             Parametros(coordenacao_ativa=True, escopo_coordenacao="global"))

    assert len(ctx_emp.log.do_tipo("pareamento")) == 0
    assert len(ctx_emp.log.do_tipo("inicio_eclusagem")) == 6
    assert len(ctx_glob.log.do_tipo("pareamento")) == 1
    assert len(ctx_glob.log.do_tipo("inicio_eclusagem")) == 4


# ------------------------------------------------------------------------------------------ 3. Nível inicial eclusa
def test_eclusa_nivel_inicial_montante_evita_reposicionamento_na_descida(grafo):
    geo = GeometriaEclusa(grafo, "EST22")
    c = comboio_padrao("A", linhas=1)
    r_desce = Roteador(grafo).rota(geo.pontas["montante"], geo.pontas["jusante"], c)

    ctx_jus = rodar_cenario(grafo, [(c, r_desce, 0)], Parametros(eclusa_nivel_inicial="jusante"))
    ctx_mon = rodar_cenario(grafo, [(comboio_padrao("A", linhas=1), r_desce, 0)],
                            Parametros(eclusa_nivel_inicial="montante"))

    assert len(ctx_jus.log.do_tipo("inicio_reposicionamento")) == 1
    assert len(ctx_mon.log.do_tipo("inicio_reposicionamento")) == 0


# ------------------------------------------------------------------------------------------ 4. Política zona crítica
def test_politica_zona_critica_altera_prioridade():
    # Carregado descendo (t=10) vs Vazio subindo (t=20):
    car_desc_v = prioridade(False, "descendo", 10.0, "A", "vazio_descendo")
    vaz_sub_v = prioridade(True, "subindo", 20.0, "B", "vazio_descendo")
    assert vaz_sub_v < car_desc_v                             # vazio vence carregado

    car_desc_d = prioridade(False, "descendo", 10.0, "A", "descendo_primeiro")
    vaz_sub_d = prioridade(True, "subindo", 20.0, "B", "descendo_primeiro")
    assert car_desc_d < vaz_sub_d                             # descendo vence subindo mesmo carregado

    p_cedo = prioridade(False, "subindo", 5.0, "A", "chegada")
    p_tarde = prioridade(True, "descendo", 10.0, "B", "chegada")
    assert p_cedo < p_tarde                                   # chegada pura vence


# ------------------------------------------------------------------------------------------ 5. Política berço terminal
def test_politica_berco_mais_proximo_escolhe_menor_distancia(grafo):
    """Em terminal multi-berço, `mais_proximo` escolhe o berço mais perto do ponto de espera ocupado."""
    multi = next(eid for eid in sorted(grafo.terminais()) if GeometriaTerminal(grafo, eid).n_bercos >= 2)
    geo = GeometriaTerminal(grafo, multi)
    espera = geo.esperas[0]
    berco_esperado = min(geo.bercos, key=lambda b: (geo.distancia(espera, b), b))
    r_sai = Roteador(grafo).rota(geo.terminal, geo.integracao, comboio_padrao("A"))

    ctx = criar_contexto(grafo, Parametros(politica_berco_terminal="mais_proximo"))
    # Inverte a lista de berços livres para garantir que `ordem` escolheria outro se não fosse `mais_proximo`
    term = ctx.terminal(multi)
    term.bercos_livres = [b for b in reversed(geo.bercos) if b != berco_esperado] + [berco_esperado]
    ctx.env.process(operar_terminal(ctx.env, comboio_padrao("A"), r_sai.segmentos[0], ctx, operacao="carregamento"))
    ctx.env.run()

    aut = ctx.log.do_tipo("autorizado_terminal")[0]
    assert aut.detalhes["berco"] == berco_esperado


# ------------------------------------------------------------------------------------------ Planilha (round-trip + erro)
def test_planilha_le_e_valida_todas_as_politicas(tmp_path, caminho_gpkg):
    g = carregar_grafo(caminho_gpkg)
    xlsx = tmp_path / "entrada.xlsx"
    criar_planilha_modelo(str(xlsx), g)

    _editar(xlsx, "Parametros", "chave", "escopo_coordenacao", "valor", "global")
    _editar(xlsx, "Parametros", "chave", "politica_eclusa", "valor", "mesmo_nivel")
    _editar(xlsx, "Parametros", "chave", "politica_travessia", "valor", "descendo_primeiro")
    _editar(xlsx, "Parametros", "chave", "politica_terminal", "valor", "descarregamento_primeiro")
    _editar(xlsx, "Parametros", "chave", "eclusa_nivel_inicial", "valor", "montante")
    _editar(xlsx, "Parametros", "chave", "politica_zona_critica", "valor", "chegada")
    _editar(xlsx, "Parametros", "chave", "politica_berco_terminal", "valor", "mais_proximo")

    e = carregar_entrada(str(xlsx), g)
    assert e.parametros.escopo_coordenacao == "global"
    assert e.parametros.politica_eclusa == "mesmo_nivel"
    assert e.parametros.politica_travessia == "descendo_primeiro"
    assert e.parametros.politica_terminal == "descarregamento_primeiro"
    assert e.parametros.eclusa_nivel_inicial == "montante"
    assert e.parametros.politica_zona_critica == "chegada"
    assert e.parametros.politica_berco_terminal == "mais_proximo"
    assert all(cfg.nivel_inicial == "montante" for cfg in e.eclusas.values())

    # Valor inválido deve levantar ErroEntrada listando a aba e a opção
    _editar(xlsx, "Parametros", "chave", "politica_eclusa", "valor", "aleatoria")
    with pytest.raises(ErroEntrada, match="politica_eclusa"):
        carregar_entrada(str(xlsx), g)
