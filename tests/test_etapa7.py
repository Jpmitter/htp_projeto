"""Etapa 7: sentido (descendo/subindo) pelo km e pelo rio, e zonas críticas com janelas, prioridade e redução de
velocidade antes da zona (sem recurso que bloqueia).

Corredor de teste: Reservatório de Bariri, km 141,8 -> 126,9, com as zonas ZC07, ZC06 e ZC05 (Tipo Duplo-Tietê),
separadas por trechos de navegação aberta (onde dá para reduzir a velocidade antes da zona)."""
import pytest

from htp import (Parametros, Roteador, carregar_entrada, carregar_grafo, comboio_padrao, criar_contexto,
                 criar_planilha_modelo, executar_rota)
from htp.modelos import Dimensoes, TipoSegmento, ZonaCriticaInfo
from htp.zonas import Janela, RegistroZona, eh_duplo_tiete, prioridade

REGRA = {"Reservatório Ilha Solteira": "subindo"}


def com_rios(g):
    """Aplica as regras da planilha (aba Rios): Ilha Solteira cresce subindo; os demais crescem descendo."""
    g.sentido_rios = {r: REGRA.get(r, "descendo") for r in {a.rio_ramal for a in g.arcos.values() if a.rio_ramal}
                      if r != "Rio Piracicaba"}
    return g


@pytest.fixture(scope="module")
def g(caminho_gpkg):
    return com_rios(carregar_grafo(caminho_gpkg))


def corredor(g):
    z7 = [g.arcos[a] for a in g.zonas_criticas["ZC07"].arcos][0]
    z5 = [g.arcos[a] for a in g.zonas_criticas["ZC05"].arcos][0]
    maior = lambda a: max((a.pmi, a.pjf), key=lambda n: g.nos[n].dist_origem_km)
    menor = lambda a: min((a.pmi, a.pjf), key=lambda n: g.nos[n].dist_origem_km)
    return maior(z7), menor(z5)                      # km 141,8 e km 126,9


def rodar(g, itens, params=None):
    """itens: (comboio, origem, destino, atraso_s)."""
    ctx = criar_contexto(g, params)
    for c, o, d, atraso in itens:
        rota = Roteador(g, params).rota(o, d, c)
        def lancar(c=c, rota=rota, atraso=atraso):
            yield ctx.env.timeout(atraso)
            yield from executar_rota(ctx.env, c, rota, ctx)
        ctx.env.process(lancar())
    ctx.env.run()
    return ctx


def ev(ctx, tipo, cid=None):
    return [e for e in ctx.log.do_tipo(tipo) if cid in (None, e.comboio_id)]


def dentro(ctx, zona, cid):
    """(entrada, saída) reais do comboio na zona."""
    ent = [e.t for e in ev(ctx, "entrada_zona", cid) if e.local == zona][0]
    sai = [e.t for e in ev(ctx, "saida_zona", cid) if e.local == zona][0]
    return ent, sai


def sobrepoe(a, b):
    return a[0] < b[1] - 1e-6 and b[0] < a[1] - 1e-6


def duplo(nome, vazio=False):
    return comboio_padrao(nome, linhas=2, carregado=not vazio)


def simples(nome, vazio=False):
    return comboio_padrao(nome, linhas=1, carregado=not vazio)


# ------------------------------------------------------------------------------------------ sentido pelo km e pelo rio
def test_sentido_so_depende_do_km_e_da_regra_do_rio(g):
    arco = g.arcos[g.zonas_criticas["ZC05"].arcos[0]]            # Reservatório Bariri: km crescente = descendo
    mais_km = max((arco.pmi, arco.pjf), key=lambda n: g.nos[n].dist_origem_km)
    menos_km = arco.pmi if mais_km == arco.pjf else arco.pjf
    assert g.sentido_corrente(arco.nome, menos_km) == "descendo"      # vai para o km maior
    assert g.sentido_corrente(arco.nome, mais_km) == "subindo"
    assert g.sentido_km(menos_km, mais_km) == 1 and g.sentido_km(mais_km, menos_km) == -1


def test_ilha_solteira_tem_regra_invertida(g):
    """Na v11, `Sentido_Correnteza` captura os 2 ramos convergentes de Ilha Solteira até a confluência PCJ24 (km 583,9):
    - ramo Paranaíba (km > 584, São Simão -> PCJ24): km cresce SUBINDO (descendo vai para km menor);
    - ramo São José dos Dourados (km < 584, Pereira Barreto -> PCJ24): km cresce DESCENDO."""
    paranaiba = g.arcos["TR_PPEnJ18_PCJ24"]      # km 630,8 -> 583,9 (PMI->PJF)
    sjd = g.arcos["TR_PCaEn1M_PPEnM13"]          # km 545,4 -> 570,7 (PMI->PJF)
    assert g.sentido_corrente(paranaiba.nome, paranaiba.pmi) == "descendo"
    assert g.sentido_corrente(paranaiba.nome, paranaiba.pjf) == "subindo"
    assert g.sentido_corrente(sjd.nome, sjd.pmi) == "descendo"
    assert g.sentido_corrente(sjd.nome, sjd.pjf) == "subindo"
    # Canal de Pereira Barreto é Bidirecional => sentido None
    canal_pb = next(a for a in g.arcos.values() if a.sentido_correnteza == "Bidirecional")
    assert g.sentido_corrente(canal_pb.nome, canal_pb.pmi) is None


def test_rio_sem_regra_nao_tem_sentido(g, caminho_gpkg):
    """Sem aba Rios, arcos com Sentido_Correnteza no gpkg (ZC05 e ponte EST29) já sabem o sentido;
    arcos sem Sentido_Correnteza (ex.: eclusa EST22) ficam None até a aba Rios ser carregada."""
    sem = carregar_grafo(caminho_gpkg)
    arco_zc = next(iter(g.zonas_criticas["ZC05"].arcos))
    assert sem.sentido_corrente(arco_zc, sem.arcos[arco_zc].pmi) == "descendo"
    arco_ponte = next(a for a in sem.arcos.values() if a.estrutura_id == "EST29")
    assert sem.sentido_corrente(arco_ponte.nome, arco_ponte.pmi) in ("descendo", "subindo")
    arco_est = next(a for a in sem.arcos.values() if a.estrutura_id == "EST22" and not a.sentido_correnteza)
    assert sem.sentido_corrente(arco_est.nome, arco_est.pmi) is None


def test_rota_sao_simao_pederneiras_desce_a_ilha_solteira_e_sobe_o_tiete(g):
    ss = next(x for e in g.terminais().values() if "LDC Sao Simao" in (e.nome or "") for x in e.nos if g.nos[x].tipo == "Terminal")
    pe = next(x for e in g.terminais().values() if "LDC Pederneiras" in (e.nome or "") for x in e.nos if g.nos[x].tipo == "Terminal")
    r = Roteador(g).rota(ss, pe, comboio_padrao("C1"))
    # No ramo Paranaíba (km > 584) desce; após PCJ24 (km <= 584) sobe o São José dos Dourados e todo o Tietê
    for s in r.segmentos:
        if s.tipo is not TipoSegmento.NAVEGACAO:
            continue
        rio = g.arcos[s.arcos[0]].rio_ramal
        km0 = g.nos[s.nos[0]].dist_origem_km
        if rio == "Reservatório Ilha Solteira" and km0 > 584:
            assert s.sentido == "descendo"
        else:
            assert s.sentido == "subindo"
    assert {s.sentido for s in r.segmentos if s.estrutura_id == "EST29"} == {"subindo"}


def test_sentido_correnteza_do_gpkg_vence_a_regra_do_rio(caminho_gpkg):
    g2 = com_rios(carregar_grafo(caminho_gpkg))
    assert g2.sentido_corrente("TR_PPEnM21_PPEM21", "PPEnM21") == "descendo"
    assert g2.sentido_corrente("TR_PPEnM21_PPEM21", "PPEM21") == "subindo"


def test_aba_rios_da_planilha(tmp_path, caminho_gpkg):
    from openpyxl import load_workbook
    from htp import ErroEntrada
    g2 = carregar_grafo(caminho_gpkg)
    xlsx = tmp_path / "e.xlsx"
    criar_planilha_modelo(str(xlsx), g2)
    e = carregar_entrada(str(xlsx), g2)
    assert e.sentido_rios["Reservatório Ilha Solteira"] == "subindo" and e.sentido_rios["Reservatório Bariri"] == "descendo"
    assert e.sentido_rios["Rio Piracicaba"] == "subindo"
    assert g2.sentido_rios == {}                                                 # não muta o grafo original
    assert e.aplicar_no_grafo(g2).sentido_rios == e.sentido_rios                 # aplicado na cópia isolada
    wb = load_workbook(xlsx)
    wb["Rios"]["B2"] = "contra"
    wb.save(xlsx)
    with pytest.raises(ErroEntrada, match="aba Rios"):
        carregar_entrada(str(xlsx), carregar_grafo(caminho_gpkg))


# ------------------------------------------------------------------------------------------ registro de janelas (unidade)
def _reg(vedada):
    return RegistroZona(ZonaCriticaInfo("ZX", ("a",), 1000.0, vedada))


def _j(cid, t_in, t_out, d, pri, dup):
    return Janela(cid, t_in, t_out, d, pri, dup)


def test_cruzamento_vedado_so_com_duplo_tiete():
    reg = _reg("Tipo Duplo-Tietê")
    reg.registrar(_j("A", 0, 100, +1, (0, 0, 0, "A"), True))
    assert reg.conflitos(_j("B", 50, 150, -1, (1, 1, 0, "B"), False), 0, 10)       # Duplo x simples: vedado
    reg2 = _reg("Tipo Duplo-Tietê")
    reg2.registrar(_j("A", 0, 100, +1, (0, 0, 0, "A"), False))
    assert not reg2.conflitos(_j("B", 50, 150, -1, (1, 1, 0, "B"), False), 0, 10)  # simples x simples: cruzam


def test_zona_sem_formacao_vedada_vale_para_todos():
    reg = _reg(None)
    reg.registrar(_j("A", 0, 100, +1, (0, 0, 0, "A"), False))
    assert reg.conflitos(_j("B", 50, 150, -1, (1, 1, 0, "B"), False), 0, 10)


def test_mesmo_sentido_e_janelas_separadas_nao_conflitam():
    reg = _reg(None)
    reg.registrar(_j("A", 0, 100, +1, (0, 0, 0, "A"), True))
    assert not reg.conflitos(_j("B", 50, 150, +1, (1, 1, 0, "B"), True), 0, 10)    # mesmo sentido
    assert not reg.conflitos(_j("C", 100, 200, -1, (1, 1, 0, "C"), True), 0, 10)   # só encosta
    assert reg.conflitos(_j("C", 100, 200, -1, (1, 1, 0, "C"), True), 30, 10)      # com margem de 30 s, conflita


def test_prioridade_vazio_depois_descendo_depois_ordem():
    assert prioridade(True, "subindo", 9, "Z") < prioridade(False, "descendo", 0, "A")       # vazio vence carregado
    assert prioridade(False, "descendo", 9, "Z") < prioridade(False, "subindo", 0, "A")      # quem desce vence
    assert prioridade(False, "descendo", 1, "Z") < prioridade(False, "descendo", 2, "A")     # quem registrou antes
    assert prioridade(False, "descendo", 1, "A") < prioridade(False, "descendo", 1, "B")


def test_ajuste_empurra_a_janela_para_depois_das_que_nao_pode_atropelar():
    reg = _reg(None)
    reg.registrar(_j("A", 0, 100, +1, (0, 0, 0, "A"), True))
    reg.registrar(_j("B", 120, 200, +1, (0, 0, 1, "B"), True))
    j = reg.ajustar(_j("C", 50, 90, -1, (1, 1, 0, "C"), True), 0, 0)
    assert (j.t_in, j.t_out) == (200, 240)               # passa por A (100) e por B (200): primeiro vão livre


def test_duplo_tiete_e_por_colunas_lado_a_lado(g):
    p = Parametros()
    assert eh_duplo_tiete(comboio_padrao("A", linhas=2, chatas_por_linha=2), p)
    assert not eh_duplo_tiete(comboio_padrao("B", linhas=1, chatas_por_linha=2), p)        # 1x2 (1 coluna): livre
    assert eh_duplo_tiete(comboio_padrao("C", linhas=2, chatas_por_linha=1), p)            # 2x1 (boca ~21 m): vedado (N2)
    assert eh_duplo_tiete(comboio_padrao("D", linhas=3, chatas_por_linha=2), p)            # 3x2 (boca ~32 m): vedado (N2)
    assert not eh_duplo_tiete(comboio_padrao("A", linhas=2), Parametros(duplo_tiete_linhas=3))   # parâmetro de entrada


# ------------------------------------------------------------------------------------------ simulação no corredor
def test_quem_desce_tem_prioridade_e_o_outro_reduz_sem_parar(g):
    """Dois Duplo-Tietê carregados em sentidos opostos: quem desce (B) passa; quem sobe (A) PREVÊ a janela de B (mesma
    função de previsão do ETA da coordenação) e reduz a velocidade antes da zona, sem parar."""
    sobe, desce = corredor(g)
    a, b = duplo("A"), duplo("B")
    ctx = rodar(g, [(a, sobe, desce, 0), (b, desce, sobe, 800)])
    assert ev(ctx, "espera_zona", "B") == [] and ev(ctx, "reducao_velocidade_zona", "B") == []
    assert ev(ctx, "reducao_velocidade_zona", "A") and ev(ctx, "espera_zona", "A") == []
    for z in ("ZC07", "ZC06", "ZC05"):
        assert not sobrepoe(dentro(ctx, z, "A"), dentro(ctx, z, "B")), z


def test_janela_curta_nao_enxerga_o_outro_e_cai_na_espera_da_entrada(g):
    """`janela_zona_s` é o horizonte da previsão: com 5 min o comboio não vê B chegando; só ao chegar à zona descobre o
    conflito e espera na entrada (a rede de segurança). Mesmo assim, nunca cruzam."""
    sobe, desce = corredor(g)
    a, b = duplo("A"), duplo("B")
    ctx = rodar(g, [(a, sobe, desce, 0), (b, desce, sobe, 800)], Parametros(janela_zona_s=300))
    assert ev(ctx, "reducao_velocidade_zona", "A") == [] and ev(ctx, "espera_zona", "A")
    for z in ("ZC07", "ZC06", "ZC05"):
        assert not sobrepoe(dentro(ctx, z, "A"), dentro(ctx, z, "B")), z


def test_a_previsao_e_uma_so_para_zona_e_para_coordenacao(g, monkeypatch):
    """A previsão de chegada que evita o cruzamento nas zonas é a MESMA do ETA do parceiro na coordenação."""
    import htp.previsao as prev
    import htp.simulacao as sim
    chamadas = []
    original = prev.prever_chegadas
    def espiao(ctx, **kw):
        chamadas.append("zona" if kw.get("zona_id") else "estrutura")
        return original(ctx, **kw)
    monkeypatch.setattr(prev, "prever_chegadas", espiao)
    monkeypatch.setattr(sim, "prever_chegadas", espiao)
    sobe, desce = corredor(g)
    rodar(g, [(duplo("A"), sobe, desce, 0), (duplo("B"), desce, sobe, 800)])               # zonas
    from htp.eclusa import GeometriaEclusa
    geo = GeometriaEclusa(g, "EST22")
    ctx = criar_contexto(g)
    for c, o, d in ((duplo("U"), geo.pontas["jusante"], geo.pontas["montante"]),
                    (duplo("D"), geo.pontas["montante"], geo.pontas["jusante"])):
        rota = Roteador(g).rota(o, d, c)
        ctx.env.process(executar_rota(ctx.env, c, rota, ctx))
    ctx.env.run()                                                                           # coordenação
    assert "zona" in chamadas and "estrutura" in chamadas


def test_eta_previsto_confere_com_a_chegada_real(g):
    """Sem atrasos, a previsão bate com a chegada: ETA calculado logo após a partida = momento em que o comboio chega
    à eclusa (início do segmento da estrutura)."""
    from htp.eclusa import GeometriaEclusa
    from htp.previsao import prever_chegadas
    geo = GeometriaEclusa(g, "EST22")
    c = simples("D")                                                           # passa inteiro: sem desmembramento no caminho
    rota = Roteador(g).rota(corredor(g)[0], geo.pontas["jusante"], c)          # do corredor de Bariri, passando pela eclusa
    ctx = criar_contexto(g)
    medido = {}
    def espiao():
        yield ctx.env.timeout(60)
        p = prever_chegadas(ctx, estrutura_id="EST22")[0]
        medido["eta_abs"] = ctx.env.now + p.eta_s
    ctx.env.process(executar_rota(ctx.env, c, rota, ctx))
    ctx.env.process(espiao())
    ctx.env.run()
    chegada = [e.t for e in ev(ctx, "autorizado", "D") if e.local == "EST22"][0]
    assert medido["eta_abs"] == pytest.approx(chegada, abs=1.0)


def test_quem_cede_reduz_a_velocidade_antes_da_zona_sem_ir_abaixo_do_minimo(g):
    """A (vazio, sobe) registra a janela de ZC06 antes de B (carregado, desce) planejar: B reduz a velocidade."""
    sobe, desce = corredor(g)
    a, b = duplo("A", vazio=True), duplo("B")
    ctx = rodar(g, [(a, sobe, desce, 0), (b, desce, sobe, 0)])
    assert ev(ctx, "espera_zona", "A") == [] and ev(ctx, "reducao_velocidade_zona", "A") == []
    red = ev(ctx, "reducao_velocidade_zona", "B")
    assert red and all(0 < e.detalhes["fator"] < 1 and e.detalhes["atraso_previsto_s"] > 0 for e in red)
    lentos = [e for e in ev(ctx, "percurso_arco", "B") if e.detalhes["limitada_por"] == "zona_critica"]
    assert lentos and all(e.detalhes["vel_nos"] >= Parametros().vel_min_nos - 1e-9 for e in lentos)
    assert ev(ctx, "espera_zona", "B") == []                 # a redução resolveu: não precisou esperar
    for z in ("ZC07", "ZC06", "ZC05"):
        assert not sobrepoe(dentro(ctx, z, "A"), dentro(ctx, z, "B")), z


def test_vazio_tem_prioridade_mesmo_subindo(g):
    sobe, desce = corredor(g)
    a, b = duplo("A", vazio=True), duplo("B")           # A vazio subindo; B carregado descendo
    ctx = rodar(g, [(a, sobe, desce, 0), (b, desce, sobe, 0)])
    assert ev(ctx, "espera_zona", "A") == [] and ev(ctx, "reducao_velocidade_zona", "A") == []
    assert ev(ctx, "espera_zona", "B") or ev(ctx, "reducao_velocidade_zona", "B")


def test_comboios_simples_cruzam_livremente(g):
    sobe, desce = corredor(g)
    a, b = simples("A"), simples("B")
    ctx = rodar(g, [(a, sobe, desce, 0), (b, desce, sobe, 0)])
    assert ev(ctx, "espera_zona") == [] and ev(ctx, "reducao_velocidade_zona") == []


def test_basta_um_duplo_tiete_para_vedar(g):
    sobe, desce = corredor(g)
    a, b = duplo("A"), simples("B")
    ctx = rodar(g, [(a, sobe, desce, 0), (b, desce, sobe, 0)])
    for z in ("ZC07", "ZC06", "ZC05"):
        assert not sobrepoe(dentro(ctx, z, "A"), dentro(ctx, z, "B")), z


def test_mesmo_sentido_nao_atrapalha(g):
    sobe, desce = corredor(g)
    a, b = duplo("A"), duplo("B")
    ctx = rodar(g, [(a, sobe, desce, 0), (b, sobe, desce, 60)])
    assert ev(ctx, "espera_zona") == [] and ev(ctx, "reducao_velocidade_zona") == []


def test_tres_comboios_terminam_sem_deadlock(g):
    sobe, desce = corredor(g)
    cs = [duplo("A"), duplo("B"), duplo("C", vazio=True), duplo("D")]
    ctx = rodar(g, [(cs[0], sobe, desce, 0), (cs[1], desce, sobe, 0), (cs[2], sobe, desce, 300), (cs[3], desce, sobe, 600)])
    assert len(ev(ctx, "saida_zona")) == 4 * 3
    # nenhum par em sentidos opostos dentro da mesma zona ao mesmo tempo
    sobem, descem = ("A", "C"), ("B", "D")
    for z in ("ZC07", "ZC06", "ZC05"):
        for x in sobem:
            for y in descem:
                assert not sobrepoe(dentro(ctx, z, x), dentro(ctx, z, y)), (z, x, y)


def test_margem_entre_janelas_e_parametro(g):
    sobe, desce = corredor(g)
    def fim(margem):
        a, b = duplo("A"), duplo("B")
        ctx = rodar(g, [(a, sobe, desce, 0), (b, desce, sobe, 0)], Parametros(zona_margem_s=margem))
        return max(e.t for e in ev(ctx, "saida_zona", "A"))
    assert fim(600) > fim(0)


def test_determinismo(g):
    sobe, desce = corredor(g)
    run = lambda: rodar(g, [(duplo("A"), sobe, desce, 0), (duplo("B"), desce, sobe, 0)]).env.now
    assert run() == pytest.approx(run())
