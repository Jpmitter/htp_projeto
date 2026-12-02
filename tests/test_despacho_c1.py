"""Testes automatizados da Etapa 3 (C1) — Liberação diluída da demanda (`modo_despacho`)."""
from openpyxl import load_workbook
import pytest

from htp import (ErroEntrada, Parametros, carregar_entrada, criar_planilha_modelo,
                 preencher_aba_demanda, rodar_entrada)


def _preparar_planilha(tmp_path, grafo, volume_t: float = 14000.0, n_comboios: int = 4):
    arq = tmp_path / "c1.xlsx"
    criar_planilha_modelo(str(arq), grafo)
    wb = load_workbook(arq)
    ws_v = wb["Viagens"]
    ws_v.delete_rows(2, ws_v.max_row)
    ws_c = wb["Comboios"]
    ws_c.delete_rows(2, ws_c.max_row)
    ws_c.append(["LDC", "LDC", n_comboios, "EMP_PADRAO", "CHATA_TIETE;CHATA_TIETE", "CHATA_TIETE;CHATA_TIETE", None, None])
    wb.save(arq)
    preencher_aba_demanda(str(arq), [{
        "mes": 2, "origem": "Terminal LDC Sao Simao", "destino": "Terminal LDC Pederneiras",
        "produto": "Soja", "volume_t": volume_t, "empresa": "LDC", "observacao": "teste C1",
    }])
    return arq


def test_c1_padrao_mensal_lote_e_validacao_opcao_planilha(tmp_path, grafo):
    """Padrão é `mensal_lote` e valores inválidos na aba Parametros levantam ErroEntrada."""
    assert Parametros().modo_despacho == "mensal_lote"
    arq = _preparar_planilha(tmp_path, grafo)
    wb = load_workbook(arq)
    ws = wb["Parametros"]
    for row in ws.iter_rows(min_row=2):
        if row[0].value == "modo_despacho":
            row[1].value = "quinzenal_invalido"
            break
    wb.save(arq)
    with pytest.raises(ErroEntrada, match="modo_despacho"):
        carregar_entrada(str(arq), grafo)


def test_c1_quatro_modos_conservam_massa_e_fecham_residuo_no_fim(tmp_path, grafo):
    """Com 14.000 t em fevereiro (28 dias = 500 t/dia) e frota 2x2 (6.000 t):
    todos os 4 modos entregam exatamente 14.000 t em 2 viagens cheias + 1 parcial."""
    arq = _preparar_planilha(tmp_path, grafo, volume_t=14000.0, n_comboios=4)
    ent = carregar_entrada(str(arq), grafo)

    tempos_partidas: dict[str, list[float]] = {}
    filas_origem: dict[str, float] = {}
    for modo in ("mensal_lote", "semanal", "diario", "estocastico_poisson"):
        ctx = rodar_entrada(grafo, ent, coordenacao=False, partida_escalonada=False, modo_despacho=modo)
        k = ctx.kpis()
        dem = k["demanda"]
        assert dem["modo_despacho"] == modo
        assert dem["volume_planejado_t"] == pytest.approx(14000.0)
        assert dem["volume_entregue_t"] == pytest.approx(14000.0)
        assert dem["saldo_restante_t"] == pytest.approx(0.0)
        assert dem["viagens_cheias"] == 2 and dem["viagens_parciais"] == 1
        inicios = sorted(ctx.log.do_tipo("inicio_viagem"), key=lambda e: e.t)
        tempos_partidas[modo] = [e.t / 86400.0 for e in inicios]
        filas_origem[modo] = k["terminais"]["EST74"]["espera_fila_total_s"]

    # Em `mensal_lote` (sem escalonamento), os 3 comboios partem imediatamente em t = 0 -> alta fila em EST74
    assert all(d == pytest.approx(0.0) for d in tempos_partidas["mensal_lote"])
    # Em `diario` (500 t/dia: d=0..11 acumula 6.000 t no dia 11; d=12..23 acumula 6.000 t no dia 23; resíduo fecha d=27)
    assert tempos_partidas["diario"] == pytest.approx([11.0, 23.0, 27.0])
    assert filas_origem["diario"] == pytest.approx(0.0)
    assert filas_origem["diario"] < filas_origem["mensal_lote"]


def test_c1_estocastico_poisson_reprodutivel_por_semente_e_crn(tmp_path, grafo):
    """Mesma semente reproduz chegadas Poisson idênticas; semente diferente altera os instantes preservando massa."""
    arq = _preparar_planilha(tmp_path, grafo, volume_t=24000.0, n_comboios=4)
    e1 = carregar_entrada(str(arq), grafo)
    e2 = carregar_entrada(str(arq), grafo)
    e3 = carregar_entrada(str(arq), grafo)
    e1.parametros.semente = e2.parametros.semente = 10
    e3.parametros.semente = 99

    c1 = rodar_entrada(grafo, e1, partida_escalonada=False, modo_despacho="estocastico_poisson")
    c2 = rodar_entrada(grafo, e2, partida_escalonada=False, modo_despacho="estocastico_poisson")
    c3 = rodar_entrada(grafo, e3, partida_escalonada=False, modo_despacho="estocastico_poisson")

    t1 = [e.t for e in c1.log.do_tipo("inicio_viagem")]
    t2 = [e.t for e in c2.log.do_tipo("inicio_viagem")]
    t3 = [e.t for e in c3.log.do_tipo("inicio_viagem")]
    assert t1 == pytest.approx(t2)
    assert t1 != pytest.approx(t3)
    assert c3.kpis()["demanda"]["volume_entregue_t"] == pytest.approx(24000.0)
