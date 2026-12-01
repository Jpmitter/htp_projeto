"""Testes automatizados da Etapa 1 — Instrumentação, Logs e KPIs Padronizados (C13, C14 e C5 Parte 1)."""
from pathlib import Path
from openpyxl import load_workbook
import pytest

from htp import (GeometriaEclusa, Parametros, Roteador, carregar_entrada, comboio_padrao,
                 criar_planilha_modelo, exportar_pacote_padronizado, preencher_aba_demanda,
                 rodar_cenario, rodar_entrada)


def test_c13_c14_decomposicao_viagem_velocidade_comercial_e_obras_arte(tmp_path, grafo):
    """Em viagem completa São Simão <-> Pederneiras, a soma das categorias fecha exatamente o ciclo,
    as velocidades comerciais obedecem trânsito > ciclo_livre >= efetiva e obras de arte fecham 100%."""
    xlsx = tmp_path / "viagem.xlsx"
    criar_planilha_modelo(str(xlsx), grafo)
    wb = load_workbook(xlsx)
    wb["Viagens"]["G2"] = "sim"      # ida e volta
    wb["Viagens"]["H2"] = "Soja"
    wb.save(xlsx)

    ent = carregar_entrada(str(xlsx), grafo)
    ctx = rodar_entrada(grafo, ent)
    k = ctx.kpis()
    v = k["viagens"]["V1"]

    soma_partes_s = (
        v["navegacao_livre_s"]
        + v["espera_zona_s"]
        + v["fila_terminal_origem_s"]
        + v["fila_terminal_destino_s"]
        + v["operacao_terminal_s"]
        + v["fila_eclusas_s"]
        + v["transposicao_eclusa_s"]
        + v["fila_pontes_canais_s"]
        + v["transposicao_ponte_canal_s"]
        + v["espera_parceiro_s"]
    )
    assert soma_partes_s == pytest.approx(v["tempo_ciclo_s"], rel=1e-9, abs=1e-6)
    assert v["distancia_efetiva_km"] == pytest.approx(v["distancia_km"])
    assert 1300.0 < v["distancia_rota_km"] < v["distancia_efetiva_km"]
    assert v["n_desmembramentos"] == 12   # 6 estruturas que desmembram na ida + 6 na volta

    # C14: velocidades comerciais padronizadas
    assert v["vel_comercial_transito_kmh"] > v["vel_comercial_ciclo_livre_kmh"] > 0.0
    # Sem concorrência de outros comboios, ciclo efetivo == ciclo estrutural livre de filas
    assert v["vel_comercial_efetiva_kmh"] == pytest.approx(v["vel_comercial_ciclo_livre_kmh"], rel=1e-9)

    # C14: decomposição em obras de arte
    assert v["camara_eclusa_s"] + v["aproximacao_desmembramento_eclusa_s"] == pytest.approx(v["transposicao_eclusa_s"])
    assert v["ponte_s"] + v["canal_s"] == pytest.approx(v["transposicao_ponte_canal_s"])
    oa = k["obras_arte"]
    soma_pct = sum(oa[c]["pct_obras_arte"] for c in ("camara_eclusa", "aproximacao_desmembramento_eclusa", "ponte", "canal"))
    assert soma_pct == pytest.approx(1.0)
    assert oa["total_obras_arte"]["tempo_total_s"] == pytest.approx(
        v["transposicao_eclusa_s"] + v["transposicao_ponte_canal_s"]
    )


def _origem_a_minutos(g, destino_no: str, minutos: float) -> str:
    from htp.simulacao import criar_contexto, tempo_de_percurso_s
    cam = Roteador(g).rota("PCM10", destino_no, comboio_padrao("X", linhas=1))
    acum, nos = 0.0, cam.nos
    c = comboio_padrao("X", linhas=1)
    ctx_tmp = criar_contexto(g)
    for i in range(len(nos) - 1, 0, -1):
        acum += tempo_de_percurso_s(ctx_tmp, c, [nos[i - 1], nos[i]])
        if acum >= minutos * 60:
            return nos[i - 1]
    return nos[0]


def test_c5_p1_decomposicao_ocupacao_eclusas_e_espera_coordenacao(grafo):
    """Confere decomposição câmara vs. deslocamento entre P.E.s e distinção entre espera pareada vs. expirada."""
    from htp.estocastico import Distribuicao, PerfilEstocastico

    geo = GeometriaEclusa(grafo, "EST22")
    jus, mon = geo.pontas["jusante"], geo.pontas["montante"]
    no_30min = _origem_a_minutos(grafo, mon, 30)
    p = Parametros(janela_coordenacao_s=50 * 60, coordenacao_ativa=True)
    r = Roteador(grafo, p)

    # 1. Espera bem-sucedida (D vem a ~30 min rio acima dentro da janela W = 50 min)
    u, d = comboio_padrao("U", "EmpA"), comboio_padrao("D", "EmpA")
    ctx_par = rodar_cenario(
        grafo,
        [(u, r.rota(jus, mon, u), 0.0),
         (d, r.rota(no_30min, jus, d), 0.0)],
        p,
        coordenacao=True,
    )
    kp = ctx_par.kpis()
    est = kp["estruturas"]["EST22"]
    assert est["tempo_camara_s"] > 0 and est["tempo_deslocamento_pe_s"] > 0
    assert est["tempo_camara_s"] + est["tempo_deslocamento_pe_s"] == pytest.approx(est["tempo_ocupado_s"])
    assert est["pct_ocupacao_camara"] + est["pct_ocupacao_deslocamento_pe"] == pytest.approx(1.0)
    assert 0.0 < est["utilizacao_so_camara"] < est["utilizacao"]
    assert kp["coordenacao"]["n_pareamentos"] == 1
    assert kp["coordenacao"]["espera_parceiro_sucesso_s"] > 0.0
    assert kp["coordenacao"]["espera_parceiro_expirada_s"] == 0.0

    # 2. Espera expirada sem pareamento (D tem ETA nominal <= W=50 min, mas sorteia velocidade ~1 nó e atrasa >> 50 min)
    p_exp = Parametros(janela_coordenacao_s=50 * 60, coordenacao_ativa=True, estocastico_ativo=True, semente=7)
    perfil_lento = PerfilEstocastico(parametros={"vel_carregado_nos": Distribuicao("uniforme", 1.0, 1.1, 1.2)})
    u2, d2 = comboio_padrao("U2", "EmpA"), comboio_padrao("D2", "EmpA")
    ctx_exp = rodar_cenario(
        grafo,
        [(u2, r.rota(jus, mon, u2), 0.0),
         (d2, r.rota(no_30min, jus, d2), 0.0)],
        p_exp,
        coordenacao=True,
        estocastico=True,
        perfil_estocastico=perfil_lento,
    )
    ke = ctx_exp.kpis()
    assert ke["coordenacao"]["parceiros_nao_vieram"] == 1
    assert ke["coordenacao"]["espera_parceiro_expirada_s"] > 0.0
    assert ke["coordenacao"]["espera_parceiro_sucesso_s"] == 0.0


def test_c13_utilizacao_mensal_e_exportacao_pacote_padronizado(tmp_path, grafo):
    """Gera demanda em 2 meses (fev e mar) com pico maior em março e valida tabelas mensais + pacote CSV/XLSX."""
    xlsx = tmp_path / "dem_mensal.xlsx"
    criar_planilha_modelo(str(xlsx), grafo)
    preencher_aba_demanda(str(xlsx), [
        {"mes": 2, "origem": "Terminal LDC Sao Simao", "destino": "Terminal LDC Pederneiras",
         "produto": "Soja", "volume_t": 6000.0, "empresa": "LDC"},
        {"mes": 3, "origem": "Terminal LDC Sao Simao", "destino": "Terminal LDC Pederneiras",
         "produto": "Milho", "volume_t": 12000.0, "empresa": "LDC"},
    ])
    ent = carregar_entrada(str(xlsx), grafo)
    ctx = rodar_entrada(grafo, ent, coordenacao=False)
    k = ctx.kpis()

    um_ecl = k["utilizacao_mensal"]["eclusas"]
    um_term = k["utilizacao_mensal"]["terminais"]
    assert {r["mes"] for r in um_ecl} == {2, 3}
    assert {r["mes_nome"] for r in um_ecl} == {"Fev", "Mar"}
    assert {"EST22", "EST28", "EST33", "EST36"} <= {r["estrutura_id"] for r in um_ecl}
    assert {"EST74", "EST17"} <= {r["estrutura_id"] for r in um_term}
    assert all("berco" in r and 0.0 <= r["utilizacao_berco"] <= 1.0 for r in um_term)

    # Março teve o dobro de volume de fevereiro -> maior utilização no berço de São Simão (EST74)
    u_fev = next(r["utilizacao_berco"] for r in um_term if r["estrutura_id"] == "EST74" and r["mes"] == 2)
    u_mar = next(r["utilizacao_berco"] for r in um_term if r["estrutura_id"] == "EST74" and r["mes"] == 3)
    assert u_mar > u_fev > 0.0

    pac = exportar_pacote_padronizado(k, str(tmp_path / "out"), prefixo="teste_")
    assert Path(pac["xlsx"]).exists()
    wb_out = load_workbook(pac["xlsx"])
    assert {
        "geral", "viagens", "estruturas", "terminais", "obras_arte",
        "utilizacao_mensal_eclusas", "utilizacao_mensal_terminais", "demanda_mes",
    } <= set(wb_out.sheetnames)
    assert len(pac["csvs"]) >= 10
