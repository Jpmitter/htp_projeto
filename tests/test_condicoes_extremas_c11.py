"""C11 — Testes de condição extrema (conservação de massa, ausência de deadlock e exceções controladas)."""
from openpyxl import load_workbook
import pytest

from htp import (Parametros, Roteador, SemRota, carregar_entrada, comboio_padrao,
                 criar_planilha_modelo, preencher_aba_demanda, rodar_cenario, rodar_entrada)
from htp.eclusa import GeometriaEclusa


def _planilha_base(tmp_path, grafo, nome="extremo.xlsx"):
    arq = tmp_path / nome
    criar_planilha_modelo(str(arq), grafo)
    wb = load_workbook(arq)
    ws_v = wb["Viagens"]
    ws_v.delete_rows(2, ws_v.max_row)
    wb.save(arq)
    return arq


def test_c11_1_comboio_unico_atende_demanda(tmp_path, grafo):
    """1 único comboio 2x2 operando a demanda de 12.000 t: conservação de massa, 0 pareamentos e sem deadlock."""
    arq = _planilha_base(tmp_path, grafo, "um_comboio.xlsx")
    preencher_aba_demanda(str(arq), [{
        "mes": 2, "origem": "Terminal LDC Sao Simao", "destino": "Terminal LDC Pederneiras",
        "produto": "Soja", "volume_t": 12000.0, "empresa": None, "observacao": "C11: 1 comboio",
    }])
    ent = carregar_entrada(str(arq), grafo)
    # Mantém apenas 1 comboio na frota
    primeiro_id = next(iter(ent.comboios))
    ent.comboios = {primeiro_id: ent.comboios[primeiro_id]}

    ctx = rodar_entrada(grafo, ent, coordenacao=True)
    k = ctx.kpis()
    assert k["demanda"]["volume_planejado_t"] == pytest.approx(12000.0)
    assert k["demanda"]["volume_entregue_t"] == pytest.approx(12000.0)
    assert k["demanda"]["saldo_restante_t"] == pytest.approx(0.0)
    assert k["coordenacao"]["n_pareamentos"] == 0
    assert len(k["viagens"]) == 2


def test_c11_2_frota_muito_grande_40_comboios_alta_contencao(tmp_path, grafo):
    """40 comboios em pool compartilhado largando juntos (partida_escalonada=False) sob alta contenção."""
    arq = _planilha_base(tmp_path, grafo, "frota_40.xlsx")
    wb = load_workbook(arq)
    ws_c = wb["Comboios"]
    ws_c.delete_rows(2, ws_c.max_row)
    ws_c.append(["FA", "EmpA", 20, "EMP_PADRAO", "CHATA_TIETE;CHATA_TIETE", "CHATA_TIETE;CHATA_TIETE", None, None])
    ws_c.append(["FB", "EmpB", 20, "EMP_PADRAO", "CHATA_TIETE;CHATA_TIETE", "CHATA_TIETE;CHATA_TIETE", None, None])
    wb.save(arq)

    preencher_aba_demanda(str(arq), [{
        "mes": 2, "origem": "Terminal LDC Sao Simao", "destino": "Terminal LDC Pederneiras",
        "produto": "Soja", "volume_t": 120000.0, "empresa": None, "observacao": "C11: 40 comboios",
    }])
    ent = carregar_entrada(str(arq), grafo)
    assert len(ent.comboios) == 40

    ctx = rodar_entrada(grafo, ent, coordenacao=True, partida_escalonada=False)
    k = ctx.kpis()
    assert k["demanda"]["volume_entregue_t"] == pytest.approx(120000.0)
    assert k["demanda"]["saldo_restante_t"] == pytest.approx(0.0)
    assert k["terminais"]["EST74"]["espera_fila_total_s"] > 0.0


def test_c11_3_eclusa_tempo_hidraulico_e_portao_zero(grafo):
    """Eclusa com tempo hidráulico, portões e amarrações de câmara iguais a zero conclui sem divisão por zero."""
    from htp import ConfigEclusa

    geo = GeometriaEclusa(grafo, "EST22")
    p = Parametros(
        eclusa_fator_enchimento=0.0,
        eclusa_portao_montante_s=0.0,
        eclusa_portao_jusante_s=0.0,
        eclusa_amarracao_montante_s=0.0,
        eclusa_amarracao_jusante_s=0.0,
    )
    c = comboio_padrao("C1")
    rota = Roteador(grafo, p).rota(geo.pontas["jusante"], geo.pontas["montante"], c)
    ctx = rodar_cenario(
        grafo, [(c, rota, 0.0)], p, coordenacao=False,
        config_eclusas={"EST22": ConfigEclusa("EST22", tempo_enchimento_s=0.0, reposicionamento_s=0.0)},
    )

    ecls = ctx.log.do_tipo("fim_eclusagem")
    assert len(ecls) == 3
    assert all(e.detalhes["duracao_s"] == 0.0 for e in ecls)
    assert ctx.env.now > 0.0


def test_c11_4_demanda_igual_a_zero(tmp_path, grafo):
    """Demanda igual a zero encerra imediatamente em t = 0 sem erros nem viagens."""
    arq = _planilha_base(tmp_path, grafo, "demanda_zero.xlsx")
    preencher_aba_demanda(str(arq), [{
        "mes": 2, "origem": "Terminal LDC Sao Simao", "destino": "Terminal LDC Pederneiras",
        "produto": "Soja", "volume_t": 0.0, "empresa": None, "observacao": "C11: demanda zero",
    }])
    ent = carregar_entrada(str(arq), grafo)
    ctx = rodar_entrada(grafo, ent)
    k = ctx.kpis()
    assert ctx.env.now == 0.0
    assert k["geral"]["tonelagem_carregada_t"] == 0.0
    assert k["viagens"] == {}


def test_c11_5_ponte_bloqueada_levanta_sem_rota(tmp_path, grafo):
    """Ponte bloqueada no corredor ativo (EST29) levanta SemRota controlada, sem laço infinito nem deadlock."""
    arq = _planilha_base(tmp_path, grafo, "ponte_bloqueada.xlsx")
    preencher_aba_demanda(str(arq), [{
        "mes": 2, "origem": "Terminal LDC Sao Simao", "destino": "Terminal LDC Pederneiras",
        "produto": "Soja", "volume_t": 6000.0, "empresa": None, "observacao": "C11: ponte bloqueada",
    }])
    ent = carregar_entrada(str(arq), grafo)
    # Bloqueia a Ponte SP333 (EST29) restringindo o comprimento máximo nos seus arcos na aba Trechos_Omissos
    from htp.limites import LimitesArco
    from htp.modelos import Dimensoes
    for nome_arco in grafo.estruturas["EST29"].arcos:
        ent.trechos_omissos[nome_arco] = LimitesArco(
            id_regra="BLOQUEIO_C11", formacoes_permitidas=(Dimensoes(1.0, 1.0, 0.5),),
            vel_max_nos=3.88, arcos=(nome_arco,),
        )

    with pytest.raises(SemRota):
        rodar_entrada(grafo, ent)
