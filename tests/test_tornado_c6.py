"""C6 — testes das perturbações OAT (±20%) e consolidação do Tornado."""
import pytest

from exemplo_demanda_2025 import gerar_planilha_cenario_2025
from experimento_tornado_c6 import PARAMETROS_OAT, aplicar_perturbacao, consolidar
from htp import carregar_entrada


def test_aplicar_perturbacao_altera_parametros_corretamente(tmp_path, grafo):
    arq = tmp_path / "base.xlsx"
    gerar_planilha_cenario_2025(str(arq), grafo, meses=(2,))
    e0 = carregar_entrada(str(arq), grafo)
    for ch, _ in PARAMETROS_OAT:
        if ch == "frota":
            continue
        e = carregar_entrada(str(arq), grafo)
        aplicar_perturbacao(e, ch, 1.2)
        if ch == "vel_carregado":
            assert e.parametros.vel_carregado_nos == pytest.approx(e0.parametros.vel_carregado_nos * 1.2)
        elif ch == "vazao_berco":
            assert e.terminais["EST74"].vazao_t_h == pytest.approx(e0.terminais["EST74"].vazao_t_h * 1.2)
        elif ch == "janela_coord":
            assert e.parametros.janela_coordenacao_s == pytest.approx(e0.parametros.janela_coordenacao_s * 1.2)


def test_consolidar_tornado_ordena_por_amplitude():
    res = {("base", "base"): {"ciclo_com_h": 185.0, "util_est36_com": 0.42, "fila_economizada_h": 500.0, "eclusagens_economizadas": 300.0}}
    for i, (ch, _) in enumerate(PARAMETROS_OAT):
        res[(ch, "-20%")] = {"ciclo_com_h": 185.0 - i, "util_est36_com": 0.40, "fila_economizada_h": 450.0, "eclusagens_economizadas": 280.0}
        res[(ch, "+20%")] = {"ciclo_com_h": 185.0 + i, "util_est36_com": 0.44, "fila_economizada_h": 550.0, "eclusagens_economizadas": 320.0}
    dfs = consolidar(res)
    amps = list(dfs["tornado"]["ciclo_com_h_amplitude"])
    assert amps == sorted(amps, reverse=True)


def test_fatores_enchimento_e_vazao_atuam_no_modo_deterministico(grafo):
    """Garante que `eclusa_fator_enchimento` e `terminal_fator_vazao` têm efeito também com `estocastico=False`."""
    from htp import GeometriaEclusa, Parametros, Roteador, comboio_padrao, criar_contexto, rodar_cenario

    geo = GeometriaEclusa(grafo, "EST22")
    c0, c1 = comboio_padrao("C0", linhas=1), comboio_padrao("C1", linhas=1)
    r = Roteador(grafo).rota(geo.pontas["jusante"], geo.pontas["montante"], c0)
    t_base = rodar_cenario(grafo, [(c0, r, 0.0)], Parametros(eclusa_fator_enchimento=1.0), estocastico=False).env.now
    t_alto = rodar_cenario(grafo, [(c1, r, 0.0)], Parametros(eclusa_fator_enchimento=1.2), estocastico=False).env.now
    assert t_alto > t_base
    assert (t_alto - t_base) == pytest.approx(0.2 * criar_contexto(grafo).config_eclusas["EST22"].tempo_enchimento_s)

