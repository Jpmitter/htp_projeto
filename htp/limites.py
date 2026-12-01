"""Limites normativos de um arco (ou conjunto de arcos) e decisão "este comboio cabe?".

[AUDITORIA - DIMENSÕES] Módulo 100% orientado a dimensões físicas (`comp_m`, `boca_m`, `calado_m`).
- As formações permitidas de um arco funcionam como OU lógico (basta o comboio caber em UMA alternativa).
- Ao agrupar vários arcos em um segmento (`combinar`), aplicamos E lógico entre os conjuntos de
  alternativas e podando alternativas dominadas (`_podar`).
- Arcos fora do Apêndice I (`formacao_omissa=True`, sem preenchimento na aba `Trechos_Omissos`)
  NÃO bloqueiam passagem e registram `formacao_omissa=True` no log para rastreabilidade.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .modelos import Arco, Dimensoes

# Tolerância contra erro de arredondamento em ponto flutuante (ex.: 21.340000000000003).
EPS = 1e-9


def _cabe(dim: Dimensoes, f: Dimensoes) -> bool:
    """True se `dim` respeita comprimento, boca e calado da formação permitida `f`."""
    if dim.comp_m > f.comp_m + EPS or dim.boca_m > f.boca_m + EPS:
        return False
    return f.calado_m is None or dim.calado_m is None or dim.calado_m <= f.calado_m + EPS


def _min_calado(a: Optional[float], b: Optional[float]) -> Optional[float]:
    """Combina dois limites de calado pegando o menor (mais restritivo); `None` = sem limite."""
    if a is None:
        return b
    if b is None:
        return a
    return min(a, b)


def _domina(a: Dimensoes, b: Dimensoes) -> bool:
    """True se `a` é pelo menos tão permissiva quanto `b` em TODAS as dimensões (permite podar `b`)."""
    if a.comp_m < b.comp_m - EPS or a.boca_m < b.boca_m - EPS:
        return False
    if a.calado_m is None:
        return True
    return b.calado_m is not None and a.calado_m >= b.calado_m - EPS


def _podar(formacoes: list[Dimensoes]) -> tuple[Dimensoes, ...]:
    """Remove alternativas dominadas por outra (e duplicadas), preservando a ordem original."""
    mantidas: list[Dimensoes] = []
    for i, f in enumerate(formacoes):
        if any(_domina(g, f) and (not _domina(f, g) or j < i) for j, g in enumerate(formacoes) if j != i):
            continue
        mantidas.append(f)
    return tuple(mantidas)


@dataclass(frozen=True)
class LimitesArco:
    """Restrições normativas consolidadas de um arco ou segmento."""
    id_regra: str                                       # Ex.: "R041" ou "R040+R041"
    formacoes_permitidas: tuple[Dimensoes, ...]         # Alternativas válidas (OU lógico)
    vel_max_nos: Optional[float] = None                 # None = .gpkg/planilha não fixa limite
    # [AUDITORIA] Campo reservado ainda não usado (zonas críticas hoje usam `ZonaCriticaInfo.formacao_vedada`).
    boca_vedacao_cruzamento_m: Optional[float] = None
    extrapolado: bool = False                           # True se Base_Normativa começar com "Extrapolado"
    calado_nulo_assumido: bool = False                  # True se calado omisso na norma (não restringe)
    formacao_omissa: bool = False                       # True se arco sem Formacoes_Permitidas (não bloqueia)
    bases_normativas: tuple[str, ...] = ()              # Rastreabilidade normativa para o log
    arcos: tuple[str, ...] = ()                         # Nomes dos arcos que originaram estes limites

    def admite(self, dim: Dimensoes) -> bool:
        """True se alguma alternativa comporta `dim`, ou se o trecho é omisso (`formacao_omissa=True`)."""
        if self.formacao_omissa and not self.formacoes_permitidas:
            return True
        return any(_cabe(dim, f) for f in self.formacoes_permitidas)

    def explica_recusa(self, dim: Dimensoes) -> Optional[str]:
        """Devolve None se `dim` cabe; senão explica em português o motivo (calado vs comp/boca)."""
        if self.admite(dim):
            return None
        sem_calado = Dimensoes(dim.comp_m, dim.boca_m, None)
        if not any(_cabe(Dimensoes(0.0, 0.0, dim.calado_m), f) for f in self.formacoes_permitidas):
            lim = max((f.calado_m for f in self.formacoes_permitidas if f.calado_m is not None), default=None)
            return f"calado {dim.calado_m:.2f} m acima do permitido ({lim} m) na regra {self.id_regra}"
        if not any(_cabe(sem_calado, f) for f in self.formacoes_permitidas):
            alts = "; ".join(f"{f.comp_m:g}x{f.boca_m:g} m" for f in self.formacoes_permitidas)
            return (f"comp {dim.comp_m:g} m x boca {dim.boca_m:g} m não cabem na regra {self.id_regra} "
                    f"(alternativas: {alts})")
        return f"nenhuma alternativa da regra {self.id_regra} comporta o comboio (combinação de dimensões)"


def construir_limites(arco: Arco, sentido: Optional[str] = None,
                      override: Optional[LimitesArco] = None) -> LimitesArco:
    """Constrói os limites de UM arco, aplicando eventual override da aba `Trechos_Omissos`
    e a redução de boca subindo (`largura_max_subindo_m`, ex.: ponte BR-487)."""
    formacoes = list(override.formacoes_permitidas if override and override.formacoes_permitidas else arco.formacoes)
    omissa = not formacoes
    if sentido == "subindo" and arco.largura_max_subindo_m is not None:
        formacoes = [Dimensoes(f.comp_m, min(f.boca_m, arco.largura_max_subindo_m), f.calado_m) for f in formacoes]
    vel = override.vel_max_nos if (override and override.vel_max_nos is not None) else arco.vel_max_nos
    return LimitesArco(
        id_regra=arco.id_regra, formacoes_permitidas=_podar(formacoes), vel_max_nos=vel,
        extrapolado=arco.extrapolado,
        calado_nulo_assumido=any(f.calado_m is None for f in formacoes) if formacoes else True,
        formacao_omissa=omissa,
        bases_normativas=(arco.base_normativa,) if arco.base_normativa else (), arcos=(arco.nome,),
    )


def combinar(limites: list[LimitesArco]) -> LimitesArco:
    """Combinação mais restritiva (E lógico) de vários `LimitesArco` de um mesmo segmento.

    Faz o produto cartesiano pegando o mínimo componente a componente de cada par `(a, b)` e
    podando redundâncias. Arcos com `formacao_omissa=True` (sem formações) atuam como elemento
    neutro (não restringem os demais arcos, mas propagam a flag `formacao_omissa=True`).
    """
    if not limites:
        raise ValueError("combinar() sem limites")
    com_form = [lim for lim in limites if lim.formacoes_permitidas or not lim.formacao_omissa]
    if com_form:
        forms = list(com_form[0].formacoes_permitidas)
        for lim in com_form[1:]:
            forms = list(_podar([Dimensoes(min(a.comp_m, b.comp_m), min(a.boca_m, b.boca_m),
                                           _min_calado(a.calado_m, b.calado_m))
                                 for a in forms for b in lim.formacoes_permitidas]))
        omissa = False
    else:
        forms = []
        omissa = True
    ids: list[str] = []
    for lim in limites:
        for i in lim.id_regra.split("+"):
            if i and i not in ids:
                ids.append(i)
    vels = [lim.vel_max_nos for lim in limites if lim.vel_max_nos is not None]
    bases: list[str] = []
    for lim in limites:
        for b in lim.bases_normativas:
            if b not in bases:
                bases.append(b)
    return LimitesArco(
        id_regra="+".join(ids), formacoes_permitidas=_podar(forms), vel_max_nos=min(vels) if vels else None,
        extrapolado=any(lim.extrapolado for lim in limites),
        calado_nulo_assumido=any(lim.calado_nulo_assumido for lim in limites),
        formacao_omissa=omissa or any(lim.formacao_omissa for lim in limites),
        bases_normativas=tuple(bases), arcos=tuple(a for lim in limites for a in lim.arcos),
    )
