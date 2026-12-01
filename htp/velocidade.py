"""Cálculo da velocidade efetiva de um comboio em um arco.

Regra: sempre adota o MENOR valor entre:
  1. Velocidade própria do comboio (do empurrador, se informada; senão `Parametros`);
  2. Limite normativo do `.gpkg` ou de `Trechos_Omissos` (`limites.vel_max_nos`), se houver;
  3. Teto opcional da estrutura (`teto_nos`);
  4. Teto global a 150 m da margem (`params.vel_max_margem_nos`, padrão 10 nós).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .frota import Comboio
from .limites import LimitesArco
from .parametros import Parametros

# Conversão física exata: 1 nó náutico = 1852 m / 3600 s = 0,514444... m/s.
NO_PARA_MS = 1852 / 3600


@dataclass(frozen=True)
class Velocidade:
    """Velocidade calculada junto da auditoria de qual regra a limitou."""
    nos: float
    limitada_por: str          # 'comboio' | 'norma' | 'estrutura' | 'margem' (ou 'zona_critica' na simulação)
    assumida: bool             # True quando o .gpkg não fixa limite no arco (usou velocidade do cenário)

    @property
    def ms(self) -> float:
        """Velocidade em m/s para calcular `tempo_s = extensao_m / vel.ms`."""
        return self.nos * NO_PARA_MS


def vel_base_nos(comboio: Comboio, params: Parametros, carregado: Optional[bool] = None) -> float:
    """Velocidade nominal do comboio em águas abertas (empurrador sobrescreve `Parametros`)."""
    car = comboio.carregado if carregado is None else carregado
    e = comboio.empurrador
    if car:
        return e.vel_carregado_nos if e.vel_carregado_nos is not None else params.vel_carregado_nos
    return e.vel_vazio_nos if e.vel_vazio_nos is not None else params.vel_vazio_nos


def velocidade_efetiva(comboio: Comboio, limites: LimitesArco, params: Parametros,
                       carregado: Optional[bool] = None, teto_nos: Optional[float] = None,
                       vel_comboio_nos: Optional[float] = None,
                       tipo_topologico: Optional[str] = None) -> Velocidade:
    """Seleciona a menor velocidade aplicável e sinaliza `assumida=True` se o arco não tem limite normativo."""
    car = comboio.carregado if carregado is None else carregado
    base = vel_base_nos(comboio, params, car) if vel_comboio_nos is None else vel_comboio_nos
    candidatos = [(base, "comboio")]
    v_norma = limites.vel_max_nos
    if tipo_topologico == "Transposicao Ponte":
        v_ponte = params.vel_ponte_carregado_nos if car else params.vel_ponte_vazio_nos
        v_norma = min(v_norma, v_ponte) if v_norma is not None else v_ponte
    if v_norma is not None:
        candidatos.append((v_norma, "norma"))
    if teto_nos is not None:
        candidatos.append((teto_nos, "estrutura"))
    candidatos.append((params.vel_max_margem_nos, "margem"))
    # `min(..., key=lambda c: c[0])`: em empate exato mantém o 1º item da lista (`comboio`).
    nos, fonte = min(candidatos, key=lambda c: c[0])
    return Velocidade(nos, fonte, assumida=(v_norma is None))
