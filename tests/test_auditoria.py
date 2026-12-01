"""Testes permanentes de regressão para cada item corrigido na Auditoria Formal (CLAUDE.md, Seção 9)."""
import pytest

from htp import (GeometriaEclusa, GeometriaTerminal, Parametros, Roteador, comboio_padrao, criar_contexto,
                 operar_terminal, rodar_cenario)
from htp.eclusa import GeometriaTravessia


# ------------------------------------------------------------------------------------------ Passo 1: B2 (k >= 3)
def test_b2_desmembramento_k3_em_eclusa_reagrupa_no_mesmo_no_e_nao_vaza_espera(grafo):
    """Comboio 3x2 na eclusa de Bariri (EST22, k = 3 grupos): todos os grupos devem ir para o MESMO ponto de espera
    principal de saída e `_principal_ocupado` deve voltar a False ao terminar."""
    geo = GeometriaEclusa(grafo, "EST22")
    c = comboio_padrao("C3", linhas=3, chatas_por_linha=2)
    r = Roteador(grafo).rota(geo.pontas["jusante"], geo.pontas["montante"], c)
    ctx = rodar_cenario(grafo, [(c, r, 0)], Parametros(coordenacao_ativa=False))
    ecl = ctx.eclusa("EST22")

    # Todos os grupos deixados e o reagrupamento a montante ocorrem no nó principal
    am_mon = [e.detalhes["no"] for e in ctx.log.do_tipo("amarracao_desmembramento")
              if e.detalhes["motivo"] in ("deixar_grupo_no_ponto_de_espera", "reagrupar_comboio")]
    assert len(am_mon) == 3
    assert set(am_mon) == {geo.esperas["montante"][0]}
    assert ecl._ocupantes_principal == {"montante": 0, "jusante": 0}
    assert ecl._principal_ocupado == {"montante": False, "jusante": False}


def test_b2_desmembramento_k4_em_ponte_br487_subindo_nao_vaza_espera(grafo):
    """Ponte BR-487 (EST77) subindo com Duplo-Tietê (k = 4 grupos, 7 passagens): reagrupa no mesmo nó e zera contador."""
    geo = GeometriaTravessia(grafo, "EST77")
    c = comboio_padrao("C4")
    r = Roteador(grafo).rota(geo.pontas["jusante"], geo.pontas["montante"], c)
    ctx = rodar_cenario(grafo, [(c, r, 0)], Parametros(coordenacao_ativa=False))
    trv = ctx.travessia("EST77")

    assert len(ctx.log.do_tipo("inicio_travessia")) == 7
    assert trv._ocupantes_principal == {"montante": 0, "jusante": 0}
    assert trv._principal_ocupado == {"montante": False, "jusante": False}


# ------------------------------------------------------------------------------------------ Passo 1: N5 (contador + promoção)
def test_n5_estrutura_com_unico_no_de_espera_usa_contador(grafo):
    """Na eclusa de Jupiá (EST49, 1 único nó de espera por lado), 2 comboios compartilhando o nó incrementam
    `_ocupantes_principal` até 2 e só zeram quando o último sai."""
    ctx = criar_contexto(grafo)
    ecl = ctx.eclusa("EST49")
    assert len(ecl.geo.esperas["jusante"]) == 1
    n1 = ecl.reservar_espera("jusante")
    n2 = ecl.reservar_espera("jusante")
    assert n1 == n2 == ecl.geo.esperas["jusante"][0]
    assert ecl._ocupantes_principal["jusante"] == 2
    ecl.liberar_espera("jusante", n1)
    assert ecl._ocupantes_principal["jusante"] == 1
    assert ecl._principal_ocupado["jusante"] is True
    ecl.liberar_espera("jusante", n2)
    assert ecl._ocupantes_principal["jusante"] == 0
    assert ecl._principal_ocupado["jusante"] is False


def test_n5_promocao_secundario_para_principal_em_eclusa(grafo):
    """Em Bariri (EST22, 2 nós de espera a jusante): A entra direto; B ocupa o principal; C vai ao secundário.
    Quando B é autorizado e sai do principal, C é promovido do secundário para o principal (evento `promocao_espera`)."""
    geo = GeometriaEclusa(grafo, "EST22")
    cs = [comboio_padrao(n, linhas=1) for n in "ABC"]
    itens = [(c, Roteador(grafo).rota(geo.pontas["jusante"], geo.pontas["montante"], c), 30 * i)
             for i, c in enumerate(cs)]
    ctx = rodar_cenario(grafo, itens, Parametros(coordenacao_ativa=False))

    proms = ctx.log.do_tipo("promocao_espera")
    assert len(proms) == 1
    assert proms[0].comboio_id == "C"
    assert proms[0].detalhes["de"] == geo.esperas["jusante"][1]
    assert proms[0].detalhes["para"] == geo.esperas["jusante"][0]
    # Ao final, todos liberaram e não há nenhum vazamento
    ecl = ctx.eclusa("EST22")
    assert ecl._ocupantes_principal == {"montante": 0, "jusante": 0}
    assert ecl._fila_principal == {"montante": [], "jusante": []}


def test_n5_promocao_secundario_para_principal_em_terminal(grafo):
    """Em terminal com >= 2 nós de espera e 1 berço, 3 comboios chegando em fila: o 3º vai ao secundário e é
    promovido ao principal quando o 1º desamarra a última barcaça e libera o principal."""
    eid = next(eid for eid in sorted(grafo.terminais())
               if GeometriaTerminal(grafo, eid).n_bercos == 1 and len(GeometriaTerminal(grafo, eid).esperas) >= 2)
    geo = GeometriaTerminal(grafo, eid)
    r_sai = Roteador(grafo).rota(geo.terminal, geo.integracao, comboio_padrao("X"))
    ctx = criar_contexto(grafo)
    for i, nome in enumerate("ABC"):
        c = comboio_padrao(nome)
        def lancar(c=c, atraso=10 * i):
            yield ctx.env.timeout(atraso)
            yield from operar_terminal(ctx.env, c, r_sai.segmentos[0], ctx, operacao="carregamento")
        ctx.env.process(lancar())
    ctx.env.run()

    proms = ctx.log.do_tipo("promocao_espera")
    assert len(proms) >= 1
    assert proms[0].detalhes["de"] == geo.esperas[1]
    assert proms[0].detalhes["para"] == geo.esperas[0]
    term = ctx.terminal(eid)
    assert term._ocupantes_principal == 0
    assert term._fila_principal == []


# ------------------------------------------------------------------------------------------ Passo 2: B4 (não amarrar já autorizado)
def test_b4_nao_amarra_na_fila_se_autorizado_durante_deslocamento_ate_espera(grafo):
    """Se B chega 10s antes de A liberar a eclusa, B é autorizado enquanto navega até o ponto de espera
    e NÃO deve gastar 120s em `amarracao_fila` depois de já autorizado."""
    geo = GeometriaEclusa(grafo, "EST22")
    r = Roteador(grafo).rota(geo.pontas["jusante"], geo.pontas["montante"], comboio_padrao("A", linhas=1))
    ctx_a = rodar_cenario(grafo, [(comboio_padrao("A", linhas=1), r, 0)], Parametros(coordenacao_ativa=False))
    t_lib_a = ctx_a.log.do_tipo("liberou_eclusa")[0].t

    ctx = rodar_cenario(
        grafo,
        [(comboio_padrao("A", linhas=1), r, 0), (comboio_padrao("B", linhas=1), r, t_lib_a - 10)],
        Parametros(coordenacao_ativa=False),
    )
    am_b = [e for e in ctx.log.do_tipo("amarracao_fila") if e.comboio_id == "B"]
    assert am_b == []
    assert ctx.eclusa("EST22")._ocupantes_principal == {"montante": 0, "jusante": 0}


# ------------------------------------------------------------------------------------------ Passo 3: B1 e B3 (executar_par)
def test_b1_par_com_lider_montante_e_camara_qualquer_nivel_faz_zero_reposicionamento(grafo):
    """Mesmo quando o líder do par chega por MONTANTE (e a câmara está em jusante) OU quando a câmara já começa
    em MONTANTE, o esquema combinado escolhe o lado inicial pelo nível atual da câmara: 0 reposicionamentos vazios."""
    geo = GeometriaEclusa(grafo, "EST22")
    viz_jus = next(v for v in grafo.g.neighbors(geo.pontas["jusante"]) if grafo.nos[v].estrutura_id != "EST22")

    # Cenário 1: líder D chega por montante, câmara está em jusante -> 0 reposicionamentos (começa subindo com U)
    d1, u1 = comboio_padrao("D", "LDC"), comboio_padrao("U", "LDC")
    r_d = Roteador(grafo).rota(geo.pontas["montante"], geo.pontas["jusante"], d1)
    r_u = Roteador(grafo).rota(viz_jus, geo.pontas["montante"], u1)
    ctx_jus = rodar_cenario(grafo, [(d1, r_d, 0), (u1, r_u, 0)],
                            Parametros(coordenacao_ativa=True, eclusa_nivel_inicial="jusante"))
    assert len(ctx_jus.log.do_tipo("pareamento")) == 1
    assert len(ctx_jus.log.do_tipo("inicio_reposicionamento")) == 0
    assert [e.detalhes["de"] for e in ctx_jus.log.do_tipo("inicio_eclusagem")] == ["jusante", "montante", "jusante", "montante"]
    assert d1.posicao_no == geo.pontas["jusante"] and u1.posicao_no == geo.pontas["montante"]

    # Cenário 2: câmara começa em montante -> 0 reposicionamentos (começa descendo com D)
    d2, u2 = comboio_padrao("D", "LDC"), comboio_padrao("U", "LDC")
    r_u2 = Roteador(grafo).rota(geo.pontas["jusante"], geo.pontas["montante"], u2)
    ctx_mon = rodar_cenario(grafo, [(u2, r_u2, 0), (d2, r_d, 0)],
                            Parametros(coordenacao_ativa=True, eclusa_nivel_inicial="montante"))
    assert len(ctx_mon.log.do_tipo("pareamento")) == 1
    assert len(ctx_mon.log.do_tipo("inicio_reposicionamento")) == 0
    ini = ctx_mon.log.do_tipo("inicio_eclusagem")
    assert [e.detalhes["de"] for e in ini] == ["montante", "jusante", "montante", "jusante"]
    assert [e.detalhes["carga_de"] for e in ini] == ["D", "U", "D", "U"]
    assert d2.posicao_no == geo.pontas["jusante"] and u2.posicao_no == geo.pontas["montante"]


def test_b3_executar_par_usa_carregado_do_dono_e_ate_grupo_escoteiro(grafo):
    """U está VAZIO (3,5 nós) e D está CARREGADO (2,0 nós) em Bariri (EST22).
    Na passagem 2 (U leva chatas CARREGADAS de D):
      - `ate_grupo` (U indo escoteiro buscar as chatas de D) usa velocidade de VAZIO (3,5 nós);
      - `aproximacao` / `camara` / `ate_espera` (levando as chatas de D) usam velocidade de CARREGADO (2,0 nós)."""
    geo = GeometriaEclusa(grafo, "EST22")
    u_vaz = comboio_padrao("U_VAZ", "LDC", carregado=False)
    d_car = comboio_padrao("D_CAR", "LDC", carregado=True)
    r_uv = Roteador(grafo).rota(geo.pontas["jusante"], geo.pontas["montante"], u_vaz, carregado=False)
    r_dc = Roteador(grafo).rota(geo.pontas["montante"], geo.pontas["jusante"], d_car, carregado=True)
    ctx = rodar_cenario(grafo, [(u_vaz, r_uv, 0), (d_car, r_dc, 0)],
                        Parametros(coordenacao_ativa=True, vel_carregado_nos=2.0, vel_vazio_nos=3.5))

    p2 = [e for e in ctx.log.do_tipo("percurso_arco") if e.detalhes.get("passagem") == 2]
    ate_grupo = [e for e in p2 if e.detalhes.get("fase") == "ate_grupo"]
    com_carga = [e for e in p2 if e.detalhes.get("fase") in ("aproximacao", "camara", "ate_espera")]
    assert ate_grupo and all(e.detalhes["vel_nos"] == pytest.approx(3.5) for e in ate_grupo)
    assert com_carga and all(e.detalhes["vel_nos"] == pytest.approx(2.0) for e in com_carga)


# ------------------------------------------------------------------------------------------ Passo 4: B6 e N2 (zonas críticas)
def test_b6_navegar_zona_reverifica_conflito_ao_acordar_da_espera(grafo):
    """Se durante a espera de A na entrada da zona crítica ZC05 o comboio B (dentro da zona) atrasar
    (janela estendida), A reavalia em laço ao acordar e só entra depois que B realmente sai."""
    from htp.zonas import Janela
    g = grafo.com_overrides({r: "descendo" for r in {a.rio_ramal for a in grafo.arcos.values() if a.rio_ramal}})
    arco = g.arcos[g.zonas_criticas["ZC05"].arcos[0]]
    no_sub, no_des = (arco.pjf, arco.pmi) if g.nos[arco.pjf].dist_origem_km > g.nos[arco.pmi].dist_origem_km else (arco.pmi, arco.pjf)
    a = comboio_padrao("A", linhas=2)
    r_a = Roteador(g).rota(no_sub, no_des, a)
    ctx = criar_contexto(g)
    reg = ctx.zona("ZC05")
    # Simula comboio B prioritário já dentro da zona [0, 100s]; em t=50s, B atrasa e sua saída vai para t=250s
    reg.registrar(Janela("B", 0.0, 100.0, 1, (0, 0, 0.0, "B"), True))

    def atrasar_b():
        yield ctx.env.timeout(50.0)
        reg.registrar(Janela("B", 0.0, 250.0, 1, (0, 0, 0.0, "B"), True))

    from htp import executar_rota
    ctx.env.process(atrasar_b())
    ctx.env.process(executar_rota(ctx.env, a, r_a, ctx))
    ctx.env.run()

    ent = ctx.log.do_tipo("entrada_zona")[0]
    esps = ctx.log.do_tipo("espera_zona")
    assert len(esps) == 2                                      # esperou 100s + 150s extras ao reavaliar!
    assert ent.t >= 250.0 - 1e-9                               # nunca entrou enquanto B ainda estava lá


def test_n2_eh_duplo_tiete_enquadra_formacoes_com_duas_ou_mais_colunas():
    from htp.zonas import eh_duplo_tiete
    p = Parametros()
    assert eh_duplo_tiete(comboio_padrao("C2x1", linhas=2, chatas_por_linha=1), p)
    assert eh_duplo_tiete(comboio_padrao("C2x2", linhas=2, chatas_por_linha=2), p)
    assert eh_duplo_tiete(comboio_padrao("C2x3", linhas=2, chatas_por_linha=3), p)
    assert eh_duplo_tiete(comboio_padrao("C3x2", linhas=3, chatas_por_linha=2), p)
    assert not eh_duplo_tiete(comboio_padrao("C1x2", linhas=1, chatas_por_linha=2), p)


# ------------------------------------------------------------------------------------------ Passo 5: N1 e A1 (câmaras e ETA)
def test_n1_todas_as_camaras_do_gpkg_respeitam_dimensoes_uteis_e_duplo_tiete_desmembra_em_jupia(grafo):
    """Confere coerência no gpkg v11: nenhuma formação permitida em arco de Câmara Eclusa excede
    `Ecl_Comp_Util_m` ou `Ecl_Larg_Util_m`, e o Duplo-Tietê desmembra em Jupiá (EST49) e Porto Primavera (EST76)."""
    dt = comboio_padrao("DT").dimensoes()
    for e in grafo.estruturas.values():
        if not e.camaras:
            continue
        arcos_cam = [grafo.arcos[a] for a in e.arcos if grafo.arcos[a].tipo_topologico == "Câmara Eclusa"]
        assert arcos_cam
        for a in arcos_cam:
            for cam in e.camaras:
                for f in a.formacoes:
                    if cam.comp_util_m is not None:
                        assert f.comp_m <= cam.comp_util_m + 1e-6, (e.id, f, cam.comp_util_m)
                    if cam.larg_util_m is not None:
                        assert f.boca_m <= cam.larg_util_m + 1e-6, (e.id, f, cam.larg_util_m)
    for eid in ("EST49", "EST76"):
        geo = GeometriaEclusa(grafo, eid)
        rota = Roteador(grafo).rota(geo.pontas["jusante"], geo.pontas["montante"], comboio_padrao("DT"))
        assert rota.segmentos_a_desmembrar() == [0]


def test_a1_eta_inclui_ciclos_desmembramento_e_fila_ao_vivo(grafo):
    """Com A1, o ETA entre Bariri (EST22) e Ibitinga (EST28) inclui ciclos e desmembramentos (erro < 5%
    em tráfego livre, em vez de +36%), e aumenta dinamicamente quando há fila em Bariri."""
    from htp.previsao import prever_chegadas

    geo22 = GeometriaEclusa(grafo, "EST22")
    geo28 = GeometriaEclusa(grafo, "EST28")
    u = comboio_padrao("U", "LDC")
    r_ul = Roteador(grafo).rota(geo22.pontas["montante"], geo28.pontas["jusante"], u)

    # 1. Tráfego livre: ETA deve bater com a chegada real em EST28 (com folga < 5%)
    ctx_prev = criar_contexto(grafo)
    ctx_prev.coord.registrar_viagem(u, r_ul, True)
    eta_livre = prever_chegadas(ctx_prev, estrutura_id="EST28")[0].eta_s

    ctx_real = rodar_cenario(grafo, [(comboio_padrao("U", "LDC"), r_ul, 0)], Parametros(coordenacao_ativa=False))
    t_real = next(e.t for e in ctx_real.log.do_tipo("chegada_espera") if e.local == "EST28")
    assert abs(eta_livre - t_real) / t_real < 0.05

    # 2. Com fila em EST22: o ETA previsto para EST28 cresce ao vivo pelo tempo da fila!
    ctx_fila = criar_contexto(grafo)
    ecl22 = ctx_fila.eclusa("EST22")
    outro = comboio_padrao("OUTRO", "ADM")
    r_outro = Roteador(grafo).rota(geo22.pontas["jusante"], geo22.pontas["montante"], outro)
    from htp import executar_rota
    ctx_fila.env.process(executar_rota(ctx_fila.env, outro, r_outro, ctx_fila))
    ctx_fila.env.run(until=10)                                 # OUTRO ocupando EST22 agora
    assert ecl22.ocupada
    ctx_fila.coord.registrar_viagem(u, r_ul, True)
    eta_com_fila = prever_chegadas(ctx_fila, estrutura_id="EST28")[0].eta_s
    assert eta_com_fila > eta_livre + 1800.0                   # reflete ao vivo a ocupação de Bariri (> 30 min)


# ------------------------------------------------------------------------------------------ Passo 6: B5, N4 e A5
def test_b5_ctx_t_passa_nomes_padronizados_e_fim_eclusagem_loga_duracao_amostrada(grafo):
    """O amostrador estocástico recebe nomes padronizados (nunca string vazia) e `fim_eclusagem.duracao_s`
    reflete exatamente a duração sorteada pelo amostrador."""
    geo = GeometriaEclusa(grafo, "EST22")
    c = comboio_padrao("A", linhas=1)
    r = Roteador(grafo).rota(geo.pontas["jusante"], geo.pontas["montante"], c)
    nomes_vistos = []

    def amostrador(valor_s, nome, rng):
        nomes_vistos.append(nome)
        return valor_s * 1.5 if nome == "eclusa_ciclo" else valor_s

    ctx = rodar_cenario(grafo, [(c, r, 0)], Parametros(coordenacao_ativa=False), amostrador=amostrador)
    assert nomes_vistos and all(n != "" for n in nomes_vistos)
    assert "eclusa_ciclo" in nomes_vistos
    ini = ctx.log.do_tipo("inicio_eclusagem")[0]
    fim = ctx.log.do_tipo("fim_eclusagem")[0]
    assert fim.detalhes["duracao_s"] == pytest.approx(fim.t - ini.t)
    assert fim.detalhes["duracao_s"] == pytest.approx(ctx.eclusa("EST22").ciclo_s * 1.5)


def test_n4_tonelagem_por_produto_registrada_na_carga_e_na_descarga(grafo):
    """Tanto o terminal de carregamento (EST74) quanto o de descarregamento (EST17) contabilizam
    `tonelagem_por_produto` nos KPIs."""
    from htp import executar_rota
    c = comboio_padrao("C7")
    c.definir_viagem(viagem_id="V7", origem="PT40", destino="PT12", produto="Soja")
    r = Roteador(grafo).rota("PT40", "PT12", c)
    ctx = criar_contexto(grafo)
    ctx.env.process(executar_rota(ctx.env, c, r, ctx, carregado=True))
    ctx.env.run()
    k = ctx.kpis()
    assert k["terminais"]["EST74"]["tonelagem_por_produto"] == {"Soja": 6000.0}
    assert k["terminais"]["EST17"]["tonelagem_por_produto"] == {"Soja": 6000.0}


def test_a5_kpis_fecham_intervalos_abertos_em_horizonte_finito(grafo):
    """Ao cortar a simulação com `env.run(until=...)` no meio de uma eclusagem e de um carregamento,
    `ctx.kpis()` contabiliza o tempo ocupado até o horizonte (utilização > 0)."""
    from htp import executar_rota
    geo = GeometriaEclusa(grafo, "EST22")
    c = comboio_padrao("A", linhas=1)
    r = Roteador(grafo).rota(geo.pontas["jusante"], geo.pontas["montante"], c)
    ctx = criar_contexto(grafo)
    ctx.env.process(executar_rota(ctx.env, c, r, ctx))
    ctx.env.run(until=1500.0)                                  # corta no meio da eclusagem em Bariri
    k = ctx.kpis()
    assert k["estruturas"]["EST22"]["tempo_ocupado_s"] == pytest.approx(1500.0)
    assert k["estruturas"]["EST22"]["utilizacao"] == pytest.approx(1.0)
