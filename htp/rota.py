"""Segmento, Rota e segmentação de um caminho de nós em blocos operacionais.

O Dijkstra (`roteador.py`) produz apenas uma lista plana de nós `[n0, n1, n2, ...]`.
`segmentar()` agrupa arcos consecutivos em `Segmento`s para que o motor SimPy trate:
  - cada estrutura inteira (eclusa, ponte, canal ou terminal) como UM segmento atômico;
  - cada bloco contínuo de navegação aberta com a mesma regra NPCF e mesma zona crítica como UM segmento.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Optional

from .limites import LimitesArco, combinar, construir_limites
from .modelos import Dimensoes, TipoSegmento

if TYPE_CHECKING:
    from .carregador import Grafo


@dataclass(frozen=True)
class Segmento:
    """Bloco contíguo da rota executado por um único handler em `simulacao.py`."""
    tipo: TipoSegmento
    estrutura_id: Optional[str]          # ID da estrutura (None em navegação aberta)
    arcos: tuple[str, ...]               # Nomes dos arcos percorridos em ordem
    nos: tuple[str, ...]                 # Nós percorridos do início ao fim (`len(nos) == len(arcos) + 1`)
    limites: LimitesArco                 # Combinação mais restritiva (E lógico) dos arcos do segmento
    sentido: Optional[str]               # 'descendo' | 'subindo' | None (via `grafo.sentido_corrente`)
    extensao_m: float
    zona_critica_id: Optional[str] = None


@dataclass
class Rota:
    """Caminho completo segmentado + dimensões do comboio no estado (carregado/vazio) da viagem."""
    segmentos: list[Segmento]
    nos: list[str]
    dim: Dimensoes                       # Comboio inteiro
    dim_minima: Dimensoes                # Unidade mínima (empurrador + 1 chata)

    def restante(self, indice: int) -> list[Segmento]:
        return self.segmentos[indice:]

    @property
    def extensao_m(self) -> float:
        return sum(s.extensao_m for s in self.segmentos)

    def segmentos_a_desmembrar(self) -> list[int]:
        """Índices dos segmentos onde o comboio inteiro NÃO cabe (mas a unidade mínima cabe)."""
        return [i for i, s in enumerate(self.segmentos) if not s.limites.admite(self.dim)]


def segmentar(grafo: "Grafo", caminho_de_nos: list[str]) -> list[Segmento]:
    """Agrupa arcos consecutivos do caminho usando uma chave de agrupamento:
      - arco de estrutura -> `(estrutura_id,)` (junta toda a estrutura em 1 segmento);
      - navegação aberta  -> `(None, id_regra, zona_critica_id)` (quebra quando regra ou zona muda)."""
    if len(caminho_de_nos) < 2:
        return []
    grupos: list[dict] = []
    # `zip(lista, lista[1:])` percorre cada par adjacente `(u, v)` do caminho.
    for u, v in zip(caminho_de_nos, caminho_de_nos[1:]):
        arco = grafo.arco_entre(u, v)
        sentido = grafo.sentido_corrente(arco.nome, u)
        lim = grafo.limites(arco.nome, sentido)
        if arco.estrutura_id:
            tipo, chave = grafo.estruturas[arco.estrutura_id].tipo, (arco.estrutura_id,)
        else:
            tipo, chave = TipoSegmento.NAVEGACAO, (None, arco.id_regra, arco.zona_critica_id)
        if grupos and grupos[-1]["chave"] == chave:
            g = grupos[-1]
            g["arcos"].append(arco.nome); g["nos"].append(v); g["lims"].append(lim)
            g["ext"] += arco.extensao_m
            g["sentido"] = g["sentido"] or sentido
        else:
            grupos.append(dict(chave=chave, tipo=tipo, estrutura_id=arco.estrutura_id, arcos=[arco.nome],
                               nos=[u, v], lims=[lim], ext=arco.extensao_m, sentido=sentido,
                               zona=arco.zona_critica_id))
    return [Segmento(tipo=g["tipo"], estrutura_id=g["estrutura_id"], arcos=tuple(g["arcos"]), nos=tuple(g["nos"]),
                     limites=combinar(g["lims"]), sentido=g["sentido"], extensao_m=g["ext"],
                     zona_critica_id=g["zona"]) for g in grupos]
