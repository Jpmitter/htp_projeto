"""C4 — testes da alocação de frota e da planilha por tamanho de frota."""
import pytest

from experimento_frota_c4 import TIPOS_FROTA, alocar_frota, gerar_planilha_frota
from htp import carregar_entrada


def test_alocar_frota_soma_n_e_reproduz_frota_real_em_17():
    assert alocar_frota(17) == [t[2] for t in TIPOS_FROTA]
    for n in range(10, 21):
        q = alocar_frota(n)
        assert sum(q) == n and all(x >= 0 for x in q)
    # monotonia: aumentar a frota nunca remove comboios de um tipo
    for n in range(10, 20):
        assert all(b >= a for a, b in zip(alocar_frota(n), alocar_frota(n + 1)))


@pytest.mark.parametrize("n", [10, 14, 20])
def test_planilha_de_frota_carrega_n_comboios(tmp_path, grafo, n):
    arq = tmp_path / f"frota_{n}.xlsx"
    gerar_planilha_frota(str(arq), grafo, n)
    ent = carregar_entrada(str(arq), grafo)
    assert len(ent.comboios) == n
    assert ent.parametros.modo_despacho == "diario" and ent.parametros.partida_escalonada is False
