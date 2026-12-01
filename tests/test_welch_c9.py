"""C9 — testes das funções analíticas do método de Welch (sem rodar simulações)."""
import pytest

from experimento_welch_warmup import analisar_modo, media_movel_welch, ponto_truncamento


def test_media_movel_welch_janela_encolhida_no_inicio_e_comprimento():
    y = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0]
    mm = media_movel_welch(y, 2)
    assert len(mm) == len(y) - 2
    assert mm[0] == pytest.approx(1.0)                 # j=1: janela de 1 ponto
    assert mm[1] == pytest.approx(2.0)                 # j=2: (1+2+3)/3
    assert mm[2] == pytest.approx(3.0)                 # j=3: janela cheia 2w+1 = 5 pontos -> (1..5)/5
    assert mm[4] == pytest.approx(5.0)


def test_ponto_truncamento_detecta_transiente_inicial():
    curva = [100.0, 150.0, 180.0, 205.0, 200.0, 201.0, 199.0, 200.0, 200.0, 200.0]
    j, regime = ponto_truncamento(curva, 0.05)
    assert regime == pytest.approx(200.0, rel=0.01)
    assert j == 4                                      # 1º ponto (1-based) após o último fora da banda de ±5%
    assert ponto_truncamento([200.0] * 10, 0.05)[0] == 1


def test_analisar_modo_blocos_mensais_removem_ciclo_estacionalidade():
    """Série com transiente no 1º 'mês' e padrão periódico depois: blocos mensais acham o truncamento no mês 2."""
    periodo, k = 10, 8
    ciclo = [1.0 * x for x in (80, 90, 100, 110, 120, 120, 110, 100, 90, 80)]       # média 100 por período
    def serie(desloc):
        s = []
        for b in range(k):
            for j in range(periodo):
                base = ciclo[j] * (0.6 if b == 0 else 1.0)                             # 1º mês 40% abaixo
                s.append((base + desloc, float(b * periodo + j)))
        return s
    r = analisar_modo([serie(0.0), serie(1.0)], janela=None, tol=0.05, periodo=periodo)
    assert r["k_blocos"] == k and r["janela"] == periodo
    assert r["b_trunc"] == 2
    assert r["razao_primeiro_regime"]["media"] == pytest.approx(0.6, abs=0.02)
