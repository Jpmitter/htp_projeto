"""Planejador de desmembramento (função pura): divide o comboio no MENOR número `k` de grupos que cabem nos limites.

[AUDITORIA - DIMENSÕES] 100% baseado nas dimensões físicas reais (`dimensoes_de_linhas` vs `limites.admite`):
  - Testa tamanhos máximos de sublinha `m` de `maior_linha` descendo até `1`: assim prioriza dividir
    por LINHAS (boca) antes de cortar as linhas no comprimento.
  - Empacota sublinhas lado a lado (`_empacotar`) enquanto ainda couberem em alguma alternativa permitida.
  - Com 1 empurrador e `k` grupos, gera `2k - 1` passagens alternadas:
    `grupo 1 -> retorno vazio -> grupo 2 -> ... -> grupo k`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .frota import Chata, Comboio, dimensoes_de_linhas
from .limites import LimitesArco
from .modelos import Dimensoes


class ImpossivelDesmembrar(Exception):
    """Levantada quando nem empurrador + 1 chata cabe nos limites (ex.: calado excedido)."""


@dataclass
class Passagem:
    """Uma única travessia da estrutura (vazia se `chatas == []`, com carga se `chatas` preenchida)."""
    sentido: str
    chatas: list[Chata]               # `[]` = retorno escoteiro do empurrador
    empurrador_id: str
    carga_alheia: bool = False
    linhas: list[list[Chata]] = field(default_factory=list)
    dim: Optional[Dimensoes] = None


@dataclass
class PlanoPassagens:
    """Plano completo gerado para atravessar uma estrutura restritiva."""
    estrutura_id: str
    passagens: list[Passagem]
    linhas_por_grupo_max: int = 0
    chatas_por_linha_max: int = 0

    def n_passagens(self) -> int:
        return len(self.passagens)

    def n_vazias(self) -> int:
        return sum(1 for p in self.passagens if not p.chatas)

    def n_grupos(self) -> int:
        return sum(1 for p in self.passagens if p.chatas)


def _oposto(sentido: Optional[str]) -> str:
    return {"descendo": "subindo", "subindo": "descendo"}.get(sentido or "", "retorno")


def _cortar(linhas: list[list[Chata]], m: int) -> list[list[Chata]]:
    """Fatia cada linha de chatas em pedaços consecutivos de no máximo `m` chatas."""
    return [l[i:i + m] for l in linhas for i in range(0, len(l), m)]


def _empacotar(comboio: Comboio, sublinhas: list[list[Chata]], limites: LimitesArco, carregado: bool):
    """Agrupa sublinhas lado a lado (guloso) enquanto o conjunto couber nos limites; `None` se alguma não couber."""
    grupos: list[list[list[Chata]]] = []
    atual: list[list[Chata]] = []
    for sl in sublinhas:
        if atual and limites.admite(dimensoes_de_linhas(comboio.empurrador, atual + [sl], carregado)):
            atual.append(sl)
            continue
        if atual:
            grupos.append(atual)
        atual = [sl]
        if not limites.admite(dimensoes_de_linhas(comboio.empurrador, atual, carregado)):
            return None
    grupos.append(atual)
    return grupos


def planejar_desmembramento(comboio: Comboio, limites: LimitesArco, sentido: Optional[str] = None,
                            carregado: Optional[bool] = None, estrutura_id: str = "") -> PlanoPassagens:
    """Escolhe a partição com menos grupos `k` (em empate, menos cortes no comprimento) e monta as `2k-1` passagens."""
    car = comboio.carregado if carregado is None else carregado
    emp = comboio.empurrador
    melhor = None
    maior_linha = max(len(l) for l in comboio.linhas if l)
    for m in range(maior_linha, 0, -1):
        grupos = _empacotar(comboio, _cortar([l for l in comboio.linhas if l], m), limites, car)
        if grupos is None:
            continue
        if melhor is None or len(grupos) < melhor[0]:
            melhor = (len(grupos), grupos, m)
    if melhor is None:
        raise ImpossivelDesmembrar(limites.explica_recusa(comboio.dimensoes_minimas(car))
                                   or "a unidade mínima não cabe")
    _, grupos, m = melhor

    passagens: list[Passagem] = []
    for i, g in enumerate(grupos):
        if i:
            passagens.append(Passagem(_oposto(sentido), [], emp.id))                # retorno vazio do empurrador
        passagens.append(Passagem(sentido or "ida", [c for l in g for c in l], emp.id, linhas=g,
                                  dim=dimensoes_de_linhas(emp, g, car)))
    return PlanoPassagens(estrutura_id, passagens, linhas_por_grupo_max=max(len(g) for g in grupos),
                          chatas_por_linha_max=max(len(l) for g in grupos for l in g))
