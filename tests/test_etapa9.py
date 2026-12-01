"""Etapa 9: terminais (geometria, berços, fila, espera, laço por barcaça, estado do comboio) e viagens completas.

Conferido no gpkg real (v10) e integrado com a planilha de entrada (aba Terminais e capacidade_t em Embarcacoes)."""
import pytest
from openpyxl import load_workbook

from htp import (ConfigTerminal, ErroEntrada, GeometriaTerminal, Parametros, Roteador, SemRota, Viagem,
                 carregar_entrada, carregar_grafo, comboio_padrao, config_terminais_padrao, criar_contexto,
                 criar_planilha_modelo, executar_rota, executar_viagem, operar_terminal, rodar_entrada)
from htp.velocidade import NO_PARA_MS

V_CAR = (10.0 / 1.852) * NO_PARA_MS     # 10 km/h em m/s (velocidade assumida nos arcos extrapolados de terminal)
V_VAZ = 8.0 * NO_PARA_MS                # 8 nós em m/s


def ev(ctx, tipo, cid=None):
    return [e for e in ctx.log.do_tipo(tipo) if cid in (None, e.comboio_id)]


def seg_terminal(grafo, eid, partindo=True):
    """Constrói um segmento de terminal isolado (partindo da origem ou chegando do rio)."""
    geo = GeometriaTerminal(grafo, eid)
    if partindo:
        nos = geo.caminho(geo.terminal, geo.integracao)
    else:
        nos = geo.caminho(geo.integracao, geo.terminal)
    segs = grafo.segmentar(nos)
    assert len(segs) == 1 and segs[0].estrutura_id == eid
    return segs[0]


# ------------------------------------------------------------------------------------------ geometria
def test_geometria_de_todos_os_45_terminais(grafo):
    """Todos os 45 terminais do gpkg v10 têm Entrada, Saida, Terminal, >=1 berço, >=1 espera alcançável e PI."""
    terms = grafo.terminais()
    assert len(terms) == 45
    for eid in sorted(terms):
        geo = GeometriaTerminal(grafo, eid)
        assert geo.entrada in grafo.nos and geo.saida in grafo.nos and geo.terminal in grafo.nos
        assert geo.integracao is not None
        assert geo.bercos and geo.esperas
        dists = [min(geo.distancia(e, b) for b in geo.bercos) for e in geo.esperas]
        assert dists == sorted(dists)
    # Berços (nós Carregamento): Granel tem 1; Areia/Turismo podem ter 2 ou 4
    assert GeometriaTerminal(grafo, "EST74").n_bercos == 1     # LDC São Simão
    assert GeometriaTerminal(grafo, "EST17").n_bercos == 1     # LDC Pederneiras
    assert GeometriaTerminal(grafo, "EST07").n_bercos == 2     # Areia Santa Isabel
    assert GeometriaTerminal(grafo, "EST14").n_bercos == 4     # Barra Bonita (Turismo)
    # Correção da v10: todos os 4 nós de espera de LDC São Simão alcançáveis
    assert len(GeometriaTerminal(grafo, "EST74").esperas) == 4


# ------------------------------------------------------------------------------------------ operação e tempo exato
def test_carregamento_tempo_exato_e_estado_do_comboio(grafo):
    """Carregamento em LDC São Simão (EST74): verifica tempo exato perna a perna e atualização de estado."""
    c = comboio_padrao("C1", carregado=False)
    c.definir_viagem(viagem_id="V1", origem="PT40", destino="PT12", produto="Soja")
    assert c.tonelagem_t == 0.0 and not c.carregado

    cfg = config_terminais_padrao(grafo, vazao_t_h=500.0)
    p = Parametros()
    ctx = criar_contexto(grafo, p, config_terminais=cfg)
    seg = seg_terminal(grafo, "EST74", partindo=True)
    ctx.env.process(operar_terminal(ctx.env, c, seg, ctx, carregado=True, operacao="carregamento"))
    ctx.env.run()

    geo = GeometriaTerminal(grafo, "EST74")
    esp, berco, sai, pi = geo.esperas[0], geo.bercos[0], geo.saida, geo.integracao
    # Tempo esperado independente:
    # 4 barcaças: (b) desamarrar 2m + (c) esp->berco vazio + (d) destampar 5m + (e) 1500/500 h
    #             + (f) tampar 5m + (g) berco->sai carregado; e 3 retornos vazios sai->esp;
    # + amarrar comboio 2m + saída sai->pi carregado.
    d_esp_berco = geo.distancia(esp, berco)
    d_berco_sai = geo.distancia(berco, sai)
    d_sai_esp = geo.distancia(sai, esp)
    d_sai_pi = geo.distancia(sai, pi)
    t_fixos = 4 * (120 + 300 + 300) + 120
    t_carga = 4 * (1500.0 / 500.0) * 3600.0
    t_desloc = 4 * (d_esp_berco / V_VAZ + d_berco_sai / V_CAR) + 3 * (d_sai_esp / V_VAZ) + d_sai_pi / V_CAR
    assert ctx.env.now == pytest.approx(t_fixos + t_carga + t_desloc, rel=1e-6)

    # Estado atualizado no agente comboio e em cada barcaça
    assert c.carregado is True
    assert c.tonelagem_t == pytest.approx(6000.0)
    assert c.produto == "Soja"
    assert c.posicao_no == pi
    assert all(ch.carga_t == 1500.0 and ch.carga == "Soja" and ch.destino == "PT12" for ch in c.chatas())

    # Log: 4 operações de barcaça, velocidade assumida nos arcos extrapolados, estado registrado no fim
    ops = ev(ctx, "operacao_barcaca", "C1")
    assert len(ops) == 4 and [e.detalhes["tonelagem_comboio_t"] for e in ops] == [1500.0, 3000.0, 4500.0, 6000.0]
    assert all(e.detalhes["velocidade_assumida"] for e in ev(ctx, "percurso_arco", "C1"))
    fim = ev(ctx, "fim_operacao_terminal", "C1")[0]
    assert fim.detalhes["tonelagem_movimentada_t"] == 6000.0 and fim.detalhes["carregado"] is True
    assert ctx.terminais["EST74"]._principal_ocupado is False
    assert ctx.terminais["EST74"].tonelagem_movimentada_t == pytest.approx(6000.0)


def test_descarregamento_tempo_exato_e_esvazia_comboio(grafo):
    """Descarregamento em LDC Pederneiras (EST17): entra por Entrada -> Espera, descarrega 4 barcaças e zera carga."""
    c = comboio_padrao("C1", carregado=True)
    c.definir_viagem(viagem_id="V1", origem="PT40", destino="PT12", produto="Milho")
    assert c.tonelagem_t == 6000.0

    cfg = config_terminais_padrao(grafo, vazao_t_h=600.0)
    ctx = criar_contexto(grafo, Parametros(), config_terminais=cfg)
    seg = seg_terminal(grafo, "EST17", partindo=False)
    ctx.env.process(operar_terminal(ctx.env, c, seg, ctx, carregado=True, operacao="descarregamento"))
    ctx.env.run()

    geo = GeometriaTerminal(grafo, "EST17")
    pi, ent, esp, berco, sai = geo.integracao, geo.entrada, geo.esperas[0], geo.bercos[0], geo.saida
    t_chegada = (geo.distancia(pi, ent) + geo.distancia(ent, esp)) / V_CAR
    t_fixos = 4 * (120 + 300 + 300) + 120
    t_descarga = 4 * (1500.0 / 600.0) * 3600.0
    t_desloc = 4 * (geo.distancia(esp, berco) / V_CAR + geo.distancia(berco, sai) / V_VAZ) + 3 * (geo.distancia(sai, esp) / V_VAZ)
    assert ctx.env.now == pytest.approx(t_chegada + t_fixos + t_descarga + t_desloc, rel=1e-6)

    assert c.carregado is False and c.tonelagem_t == 0.0 and c.produto is None
    assert c.posicao_no == sai
    assert all(ch.carga_t == 0.0 and ch.carga is None for ch in c.chatas())
    assert ctx.terminais["EST17"]._principal_ocupado is False


# ------------------------------------------------------------------------------------------ fila e múltiplos berços
def test_terminal_um_berco_enfileira_e_retém_ate_ultima_barcaca(grafo):
    """Em terminal de 1 berço (EST17), o 2º comboio espera no ponto secundário, amarra na fila e só entra após o 1º liberar."""
    a, b = comboio_padrao("A", carregado=True), comboio_padrao("B", carregado=True)
    ctx = criar_contexto(grafo)
    seg = seg_terminal(grafo, "EST17", partindo=False)

    def lancar(c, atraso):
        yield ctx.env.timeout(atraso)
        yield from operar_terminal(ctx.env, c, seg, ctx, carregado=True, operacao="descarregamento")

    ctx.env.process(lancar(a, 0))
    ctx.env.process(lancar(b, 60))
    ctx.env.run()

    geo = GeometriaTerminal(grafo, "EST17")
    assert ev(ctx, "chegada_espera", "A")[0].detalhes["no"] == geo.esperas[0]
    assert ev(ctx, "chegada_espera", "B")[0].detalhes["no"] == geo.esperas[1]    # principal ocupado por A
    # B amarra no secundário e, quando A libera o principal ao desamarrar a 4ª barcaça, B é promovido ao principal
    assert [e.detalhes["no"] for e in ev(ctx, "amarracao_fila", "B")] == [geo.esperas[1], geo.esperas[0]]
    assert len(ev(ctx, "promocao_espera", "B")) == 1
    assert ev(ctx, "autorizado_terminal", "B")[0].t == pytest.approx(ev(ctx, "liberou_terminal", "A")[0].t)
    assert ev(ctx, "autorizado_terminal", "B")[0].detalhes["espera_fila_s"] > 0
    assert ctx.terminais["EST17"]._principal_ocupado is False


def test_terminal_com_dois_bercos_atende_dois_em_paralelo_e_enfileira_o_terceiro(grafo):
    """Em EST07 (2 nós Carregamento = 2 correias/berços), A e B operam simultaneamente e C aguarda na fila."""
    a, b, c = [comboio_padrao(n, linhas=1, chatas_por_linha=1, carregado=False) for n in "ABC"]
    ctx = criar_contexto(grafo)
    seg = seg_terminal(grafo, "EST07", partindo=True)

    for comboio, atraso in ((a, 0), (b, 10), (c, 20)):
        def lancar(comboio=comboio, atraso=atraso):
            yield ctx.env.timeout(atraso)
            yield from operar_terminal(ctx.env, comboio, seg, ctx, carregado=True, operacao="carregamento")
        ctx.env.process(lancar())
    ctx.env.run()

    aut_a = ev(ctx, "autorizado_terminal", "A")[0]
    aut_b = ev(ctx, "autorizado_terminal", "B")[0]
    aut_c = ev(ctx, "autorizado_terminal", "C")[0]
    assert aut_a.detalhes["espera_fila_s"] == 0 and aut_b.detalhes["espera_fila_s"] == 0
    assert aut_a.detalhes["berco"] != aut_b.detalhes["berco"]          # usaram os 2 berços distintos em paralelo
    assert aut_c.detalhes["espera_fila_s"] > 0
    assert aut_c.t == pytest.approx(min(ev(ctx, "liberou_terminal", "A")[0].t, ev(ctx, "liberou_terminal", "B")[0].t))


# ------------------------------------------------------------------------------------------ inoperante e planilha
def test_terminais_inoperantes_dao_sem_rota(grafo):
    """Terminais Inoperante não podem ser origem nem destino (SemRota com motivo explícito)."""
    c = comboio_padrao("C1")
    for no in ("PT1", "PT4"):   # Conchas e Torque Pederneiras
        with pytest.raises(SemRota, match="inoperante"):
            Roteador(grafo).rota("PT40", no, c)


def test_planilha_aba_terminais_e_capacidade_valem_na_simulacao(tmp_path, caminho_gpkg):
    """Vazão da aba Terminais, capacidade_t de Embarcacoes e tempos de terminal em Parametros governam a simulação."""
    g = carregar_grafo(caminho_gpkg)
    xlsx = tmp_path / "e.xlsx"
    criar_planilha_modelo(str(xlsx), g)
    wb = load_workbook(xlsx)
    # Altera vazão de EST74 para 1000 t/h e capacidade das chatas para 1000 t (1 h por barcaça)
    ws = wb["Terminais"]
    cab_t = [c.value for c in ws[1]]
    for row in ws.iter_rows(min_row=2):
        if row[cab_t.index("estrutura_id")].value == "EST74":
            row[cab_t.index("vazao_t_h")].value = 1000
    ws = wb["Embarcacoes"]
    cab_e = [c.value for c in ws[1]]
    for row in ws.iter_rows(min_row=2):
        if row[cab_e.index("tipo")].value == "chata":
            row[cab_e.index("capacidade_t")].value = 1000
    wb.save(xlsx)

    e = carregar_entrada(str(xlsx), g)
    assert e.terminais["EST74"].vazao_t_h == 1000.0
    assert e.comboios["LDC1"].capacidade_t == 4000.0

    ctx = criar_contexto(e.aplicar_no_grafo(g), e.parametros, config_eclusas=e.eclusas, config_terminais=e.terminais)
    seg = seg_terminal(g, "EST74", partindo=True)
    ctx.env.process(operar_terminal(ctx.env, e.comboios["LDC1"], seg, ctx, carregado=True, operacao="carregamento"))
    ctx.env.run()
    ops = ev(ctx, "operacao_barcaca", "LDC1")
    assert all(x.detalhes["duracao_s"] == pytest.approx(3600.0) for x in ops)


def test_planilha_terminal_operante_faltando_da_erro(tmp_path, caminho_gpkg):
    """Apagar um terminal operante da aba Terminais deve levantar ErroEntrada."""
    g = carregar_grafo(caminho_gpkg)
    xlsx = tmp_path / "e.xlsx"
    criar_planilha_modelo(str(xlsx), g)
    wb = load_workbook(xlsx)
    ws = wb["Terminais"]
    for row in list(ws.iter_rows(min_row=2)):
        if row[0].value == "EST74":
            ws.delete_rows(row[0].row)
    wb.save(xlsx)
    with pytest.raises(ErroEntrada, match="EST74"):
        carregar_entrada(str(xlsx), g)


# ------------------------------------------------------------------------------------------ viagem completa ida e volta
def test_viagem_completa_sao_simao_pederneiras_ida_e_volta(tmp_path, caminho_gpkg):
    """Ida carregada (carrega em São Simão -> navega -> descarrega em Pederneiras) + volta vazia até São Simão."""
    g = carregar_grafo(caminho_gpkg)
    xlsx = tmp_path / "e.xlsx"
    criar_planilha_modelo(str(xlsx), g)
    wb = load_workbook(xlsx)
    # Marca volta=sim na viagem V1 e acrescenta uma 2ª viagem V2 para o mesmo comboio (carrega de novo!)
    wb["Viagens"]["G2"] = "sim"
    wb["Viagens"]["H2"] = "Soja"
    wb["Viagens"].append(["V2", "LDC1", "Terminal LDC Sao Simao", "Terminal LDC Pederneiras", 0, "sim", "nao", "Milho"])
    wb.save(xlsx)

    entrada = carregar_entrada(str(xlsx), g)
    ctx = rodar_entrada(g, entrada)
    c1 = entrada.comboios["LDC1"]

    assert c1.viagens_concluidas == 2
    assert c1.carregado is False and c1.tonelagem_t == 0.0
    # 2 carregamentos em EST74 (Soja e Milho) + 2 descarregamentos em EST17
    fins = ev(ctx, "fim_operacao_terminal", "LDC1")
    assert [(f.local, f.detalhes["operacao"], f.detalhes["produto"]) for f in fins] == [
        ("EST74", "carregamento", "Soja"),
        ("EST17", "descarregamento", None),
        ("EST74", "carregamento", "Milho"),
        ("EST17", "descarregamento", None),
    ]
    assert len(ev(ctx, "chegada_terminal", "LDC1")) == 1   # retorno vazio de V1 a EST74
    assert ctx.terminais["EST74"].tonelagem_movimentada_t == pytest.approx(12000.0)
    assert ctx.terminais["EST17"].tonelagem_movimentada_t == pytest.approx(12000.0)
    # Determinismo: ordem cronológica estrita
    ts = [e.t for e in ctx.log.eventos]
    assert ts == sorted(ts)
