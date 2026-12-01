"""Etapa 10: KPIs (`LogEventos.kpis`, `calcular_kpis`), comparação A/B, exportação CSV/XLSX e preparo estocástico.

Conferido no gpkg real (v10)."""
import pandas as pd
import pytest
from openpyxl import load_workbook

from htp import (GeometriaEclusa, GeometriaTerminal, LogEventos, Parametros, Roteador, carregar_entrada, carregar_grafo,
                 comboio_padrao, comparar_ab, criar_contexto, criar_planilha_modelo, exportar_kpis_csv,
                 exportar_kpis_xlsx, kpis_para_dataframes, operar_terminal, rodar_cenario, rodar_entrada)


def test_kpis_log_vazio_nao_falha():
    """Log vazio devolve estrutura completa com zeros, sem divisão por zero."""
    k = LogEventos().kpis()
    assert k["geral"]["tempo_total_s"] == 0.0 and k["geral"]["total_eventos"] == 0
    assert k["viagens"] == {} and k["estruturas"] == {} and k["terminais"] == {}
    assert k["auditoria_velocidade"]["pct_distancia_assumida"] == 0.0


def test_kpis_viagem_completa_ida_e_volta(tmp_path, caminho_gpkg):
    """Confere KPIs de viagem, estruturas, terminais e auditoria de velocidade na rota São Simão <-> Pederneiras."""
    g = carregar_grafo(caminho_gpkg)
    xlsx = tmp_path / "e.xlsx"
    criar_planilha_modelo(str(xlsx), g)
    wb = load_workbook(xlsx)
    wb["Viagens"]["G2"] = "sim"          # volta = sim
    wb["Viagens"]["H2"] = "Soja"
    wb.save(xlsx)

    entrada = carregar_entrada(str(xlsx), g)
    ctx = rodar_entrada(g, entrada)
    k = ctx.kpis()

    # Geral e viagem
    assert k["geral"]["tempo_total_s"] == pytest.approx(ctx.env.now)
    assert k["geral"]["tonelagem_carregada_t"] == pytest.approx(6000.0)
    assert k["geral"]["tonelagem_descarregada_t"] == pytest.approx(6000.0)
    assert "V1" in k["viagens"]
    v1 = k["viagens"]["V1"]
    assert v1["tempo_ciclo_s"] == pytest.approx(ctx.env.now)
    assert v1["produto"] == "Soja" and v1["volta"] is True
    assert v1["tonelagem_carregada_t"] == 6000.0 and v1["tonelagem_descarregada_t"] == 6000.0
    assert 1300 < v1["distancia_km"] < 1500   # ida + volta (~1306 km) + 12 desmembramentos + manobras de terminal

    # Estruturas: 4 eclusas (cada uma com 3 eclusagens na ida + 3 na volta = 6)
    for eid in ("EST22", "EST28", "EST33", "EST36"):
        est = k["estruturas"][eid]
        assert est["eclusagens"] == 6 and est["eclusagens_vazias"] == 2
        assert est["desmembramentos"] == 2
        assert 0.0 < est["utilizacao"] < 1.0
        assert est["espera_fila_total_s"] == 0.0

    # Terminais: carregamento em EST74 (Soja) e descarregamento em EST17
    t_orig, t_dest = k["terminais"]["EST74"], k["terminais"]["EST17"]
    assert t_orig["carregamentos"] == 1 and t_orig["descarregamentos"] == 0
    assert t_orig["tonelagem_por_produto"] == {"Soja": 6000.0}
    assert t_dest["descarregamentos"] == 1 and t_dest["tonelagem_movimentada_t"] == 6000.0
    assert 0.0 < t_orig["utilizacao_bercos"] < 1.0 and 0.0 < t_dest["utilizacao_bercos"] < 1.0

    # Auditoria de velocidade assumida
    aud = k["auditoria_velocidade"]
    assert aud["arcos_percorridos"] > 0 and aud["arcos_velocidade_assumida"] > 0
    assert 0.0 < aud["pct_distancia_assumida"] <= 1.0


def test_kpis_zonas_criticas(caminho_gpkg):
    """Confere KPIs de passagens, tempo dentro da zona, reduções de velocidade e esperas em ZC05..ZC07."""
    g = carregar_grafo(caminho_gpkg)
    g.sentido_rios = {r: ("subindo" if r == "Reservatório Ilha Solteira" else "descendo")
                      for r in {a.rio_ramal for a in g.arcos.values() if a.rio_ramal} if r != "Rio Piracicaba"}
    z7 = g.arcos[g.zonas_criticas["ZC07"].arcos[0]]
    z5 = g.arcos[g.zonas_criticas["ZC05"].arcos[0]]
    no_a = max((z7.pmi, z7.pjf), key=lambda n: g.nos[n].dist_origem_km)
    no_b = min((z5.pmi, z5.pjf), key=lambda n: g.nos[n].dist_origem_km)
    a, b = comboio_padrao("A", carregado=False), comboio_padrao("B", carregado=True)
    r = Roteador(g)
    ctx = rodar_cenario(g, [(a, r.rota(no_a, no_b, a), 0), (b, r.rota(no_b, no_a, b), 0)])
    k = ctx.kpis()
    for zid in ("ZC05", "ZC06", "ZC07"):
        z = k["zonas_criticas"][zid]
        assert z["passagens"] == 2 and z["tempo_dentro_total_s"] > 0
    assert k["zonas_criticas"]["ZC06"]["reducoes_velocidade"] >= 1
    assert k["zonas_criticas"]["ZC06"]["atraso_previsto_total_s"] > 0


def test_comparar_ab_coordenacao_mesma_semente(grafo):
    """Comparação A/B em Bariri (EST22): quantifica economia de 2 eclusagens e tempo com a mesma semente."""
    geo = GeometriaEclusa(grafo, "EST22")
    p = Parametros(semente=42)

    def cenario():
        u, d = comboio_padrao("U", "EmpA"), comboio_padrao("D", "EmpA")
        r = Roteador(grafo, p)
        return [(u, r.rota(geo.pontas["jusante"], geo.pontas["montante"], u), 0),
                (d, r.rota(geo.pontas["montante"], geo.pontas["jusante"], d), 0)]

    ctx_sem = rodar_cenario(grafo, cenario(), p, coordenacao=False)
    ctx_com = rodar_cenario(grafo, cenario(), p, coordenacao=True)
    ab = comparar_ab(ctx_sem, ctx_com)

    assert ab["semente_sem"] == ab["semente_com"] == 42
    delta = ab["delta"]
    assert delta["eclusagens_economizadas"] == 2
    assert delta["passagens_economizadas_pares"] == 2
    assert delta["n_pareamentos"] == 1
    assert delta["tempo_economizado_s"] > 0 and delta["tempo_economizado_pct"] > 0.2


def test_utilizacao_terminal_multiplos_bercos(grafo):
    """Em terminal de 2 berços (EST07), utilização divide por `n_bercos = 2` e permanece <= 1."""
    geo = GeometriaTerminal(grafo, "EST07")
    seg = grafo.segmentar(geo.caminho(geo.terminal, geo.integracao))[0]
    ctx = criar_contexto(grafo)
    for nome in ("A", "B"):
        c = comboio_padrao(nome, linhas=1, chatas_por_linha=1, carregado=False)
        ctx.env.process(operar_terminal(ctx.env, c, seg, ctx, carregado=True, operacao="carregamento"))
    ctx.env.run()
    t = ctx.kpis()["terminais"]["EST07"]
    assert t["n_bercos"] == 2 and t["operacoes"] == 2
    assert 0.8 < t["utilizacao_bercos"] <= 1.0 + 1e-9


def test_exportacao_csv_dataframes_e_xlsx(tmp_path, grafo):
    """Confere exportação do log para CSV e dos KPIs para DataFrames, CSVs e Excel (.xlsx)."""
    geo = GeometriaEclusa(grafo, "EST22")
    u, d = comboio_padrao("U", "EmpA"), comboio_padrao("D", "EmpA")
    r = Roteador(grafo)
    ctx = rodar_cenario(grafo, [(u, r.rota(geo.pontas["jusante"], geo.pontas["montante"], u), 0),
                                (d, r.rota(geo.pontas["montante"], geo.pontas["jusante"], d), 0)],
                        coordenacao=True)
    k = ctx.kpis()

    # Log CSV
    arq_log = tmp_path / "eventos.csv"
    ctx.log.para_csv(str(arq_log))
    df_log = pd.read_csv(arq_log)
    assert len(df_log) == len(ctx.log.eventos) and {"t", "comboio_id", "tipo", "local"} <= set(df_log.columns)

    # KPIs DataFrames + CSV + XLSX
    dfs = kpis_para_dataframes(k)
    assert set(dfs) == {"geral", "viagens", "estruturas", "zonas_criticas", "terminais"}
    arqs = exportar_kpis_csv(k, str(tmp_path / "csvs"))
    assert len(arqs) == 5
    arq_xlsx = tmp_path / "kpis.xlsx"
    exportar_kpis_xlsx(k, str(arq_xlsx))
    wb = load_workbook(arq_xlsx)
    assert set(wb.sheetnames) == {"geral", "viagens", "estruturas", "zonas_criticas", "terminais"}


def test_preparo_estocastico_reprodutivel_por_semente(grafo):
    """Com `amostrador` plugado em `ctx.t`, mesma semente reproduz tempo idêntico; semente diferente varia."""
    geo = GeometriaEclusa(grafo, "EST22")
    amostrador = lambda valor_s, nome, rng: valor_s * rng.uniform(0.85, 1.15)

    def rodar(semente):
        c = comboio_padrao("A", linhas=1)
        r = Roteador(grafo).rota(geo.pontas["jusante"], geo.pontas["montante"], c)
        return rodar_cenario(grafo, [(c, r, 0)], Parametros(semente=semente), amostrador=amostrador).env.now

    t1a, t1b = rodar(123), rodar(123)
    t2 = rodar(999)
    assert t1a == pytest.approx(t1b, rel=1e-12)      # mesma semente => reprodutível
    assert t1a != pytest.approx(t2, rel=1e-6)        # semente diferente => amostra diferente
