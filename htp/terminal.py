"""Terminal: geometria (do gpkg), vazão configurada, fila plugável e múltiplos berços físicos.

Este módulo define a ESTRUTURA e a FILA dos terminais; a sequência de manobras barcaça a barcaça
(desamarrar, levar ao berço, destampar, carregar/descarregar, tampar, levar à saída, amarrar o
comboio) é executada por `operar_terminal()` em `htp/simulacao.py`.

Regras operacionais (etapa 9):
- Cada nó `Carregamento` do terminal no gpkg representa fisicamente uma correia transportadora
  (ou seja, 1 berço de operação). Terminais de granel costumam ter 1 berço; terminais com múltiplos
  nós `Carregamento` (ex.: areia/turismo) conseguem atender até `n_bercos` comboios em paralelo.
- O comboio retém o berço alocado desde a autorização até concluir TODAS as suas barcaças e amarrar
  o comboio completo no ponto de saída (`Saida`).
- Pontos de espera seguem a mesma regra das demais estruturas: o nó `Espera` mais próximo do(s)
  berço(s) ("principal") tem capacidade 1; os demais têm capacidade ilimitada.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Optional

import networkx as nx
import simpy

from .carregador import Grafo
from .eclusa import PoliticaEclusagem, PoliticaFIFO
from .frota import Comboio
from .modelos import TipoSegmento

if TYPE_CHECKING:
    from .simulacao import Contexto

# Vazão inicial (placeholder) usada apenas para gerar a planilha modelo; o usuário substitui na aba Terminais.
VAZAO_PADRAO_T_H = 500.0   # placeholder (substituir por terminal na aba Terminais da planilha)


# ------------------------------------------------------------------------------------------ configuração (entrada)
@dataclass
class ConfigTerminal:
    """Parâmetros DIGITADOS por terminal (aba `Terminais` da planilha de entrada)."""
    estrutura_id: str
    vazao_t_h: float                  # vazão de carregamento/descarregamento por berço (t/h)


def config_terminais_padrao(grafo: Grafo, vazao_t_h: float = VAZAO_PADRAO_T_H) -> dict[str, ConfigTerminal]:
    """Gera valores iniciais (placeholders) para todos os terminais do gpkg."""
    return {eid: ConfigTerminal(eid, vazao_t_h) for eid in sorted(grafo.terminais())}


# ------------------------------------------------------------------------------------------ geometria (do gpkg)
class GeometriaTerminal:
    """Subgrafo interno de um terminal: entrada, saída, berços (`Carregamento`), esperas e nó de integração.

    Derivado 100% do `.gpkg`:
    - `entrada`: nó `Entrada` por onde o comboio chega do rio;
    - `saida`: nó `Saida` onde as barcaças operadas são agrupadas e o comboio sai para o rio;
    - `terminal`: nó `Terminal` lógico (usado como origem/destino no roteador);
    - `bercos`: lista ordenada de nós `Carregamento` (cada nó = 1 correia transportadora / 1 berço);
    - `integracao`: nó externo ao terminal que o conecta ao canal principal do rio (se houver);
    - `esperas`: nós `Espera` alcançáveis a partir de `entrada`, ordenados pela menor distância aos berços
      (índice 0 = principal com capacidade 1; demais = secundários ilimitados).
    """

    def __init__(self, grafo: Grafo, estrutura_id: str):
        est = grafo.estruturas[estrutura_id]
        if est.tipo is not TipoSegmento.TERMINAL:
            raise ValueError(f"{estrutura_id} não é um terminal (tipo {est.tipo.value})")
        self.estrutura_id = estrutura_id
        self.sub = nx.Graph()
        for nome in est.arcos:
            a = grafo.arcos[nome]
            self.sub.add_edge(a.pmi, a.pjf, w=a.extensao_m)
        nos = [grafo.nos[n] for n in est.nos]
        self.entrada = next(n.nome for n in nos if n.tipo == "Entrada")
        self.saida = next(n.nome for n in nos if n.tipo == "Saida")
        self.terminal = next(n.nome for n in nos if n.tipo == "Terminal")
        self.bercos = sorted(n.nome for n in nos if n.tipo == "Carregamento")
        if not self.bercos:
            raise ValueError(f"Terminal {estrutura_id} sem nó de Carregamento no gpkg")
        nos_est = set(est.nos)
        externos = sorted(n for n in self.sub.nodes if n not in nos_est)
        self.integracao: Optional[str] = externos[0] if externos else None
        # Pontos de espera alcançáveis ordenados do mais próximo ao mais distante do(s) berço(s).
        esps = [n.nome for n in nos if n.tipo == "Espera" and nx.has_path(self.sub, self.entrada, n.nome)]
        esps.sort(key=lambda e: min(self.distancia(e, b) for b in self.bercos))
        if not esps:
            raise ValueError(f"Terminal {estrutura_id} sem nó de Espera alcançável no gpkg")
        self.esperas: list[str] = esps

    @property
    def n_bercos(self) -> int:
        """Quantidade de berços (correias transportadoras) que podem operar simultaneamente."""
        return len(self.bercos)

    def caminho(self, a: str, b: str) -> list[str]:
        """Menor caminho interno (lista de nós) entre dois nós do terminal."""
        return nx.shortest_path(self.sub, a, b, weight="w")

    def distancia(self, a: str, b: str) -> float:
        """Distância interna em metros entre dois nós do terminal."""
        return nx.shortest_path_length(self.sub, a, b, weight="w")


# ------------------------------------------------------------------------------------------ fila e berços
@dataclass
class PedidoTerminal:
    """Ticket colocado na fila do terminal por um comboio que vai carregar ou descarregar.

    Diferença sutil em relação a `Pedido` (da eclusa): aqui `autorizado.succeed(berco)` passa o
    NOME DO NÓ-BERÇO alocado como valor do evento. Assim, no processo do comboio, fazer
    `berco = yield pedido.autorizado` bloqueia até haver berço livre e já devolve qual berço usar.
    """
    comboio: Comboio
    operacao: str                     # 'carregamento' | 'descarregamento'
    chegada_s: float
    autorizado: simpy.Event           # dispara com o nome do nó-berço alocado (ex.: 'PTC40')
    liberado: simpy.Event             # o comboio dispara ao liberar o berço
    berco: Optional[str] = None
    detalhes: dict = field(default_factory=dict)
    no_espera: Optional[str] = None   # nó de espera ocupado pelo comboio (usado por `politica_berco='mais_proximo'`)


class PoliticaTerminalPorOperacao(PoliticaEclusagem):
    """Prioriza pedidos de um tipo de operação ('descarregamento' ou 'carregamento'); desempata por FIFO."""

    def __init__(self, operacao_prioritaria: str):
        self.operacao_prioritaria = operacao_prioritaria

    def escolher(self, fila, terminal):
        return min(enumerate(fila), key=lambda ix: (0 if ix[1].operacao == self.operacao_prioritaria else 1, ix[0]))[1]


def criar_politica_terminal(nome: str) -> PoliticaEclusagem:
    """Fábrica de política de fila para terminais a partir do nome digitado na planilha."""
    chave = (nome or "fifo").strip().lower()
    if chave == "fifo":
        return PoliticaFIFO()
    if chave == "descarregamento_primeiro":
        return PoliticaTerminalPorOperacao("descarregamento")
    if chave == "carregamento_primeiro":
        return PoliticaTerminalPorOperacao("carregamento")
    raise ValueError(f"Política de terminal desconhecida: {nome!r} "
                     "(opções: ['carregamento_primeiro', 'descarregamento_primeiro', 'fifo'])")


class Terminal:
    """Gerencia fila (política plugável), `n_bercos` berços físicos (`Carregamento`) e pontos de espera.

    Diferença arquitetural importante em relação a `EstruturaComFila` (eclusa/ponte/canal):
    - Na eclusa só entra 1 comboio por vez, então `_gestor` pode simplesmente fazer `yield pedido.liberado`.
    - No terminal podem existir `n_bercos >= 2` operando EM PARALELO. Por isso `_gestor` NÃO espera
      `pedido.liberado` diretamente: ao alocar um berço (`_escolher_berco`), ele dispara um
      mini-processo auxiliar `_aguardar_liberacao(pedido, berco)` em paralelo e imediatamente volta ao
      loop para atender outro comboio caso ainda haja berços livres na lista!
    - Quando qualquer comboio dispara `pedido.liberado.succeed()`, seu `_aguardar_liberacao` devolve o
      berço a `self.bercos_livres` e chama `_notificar()` para acordar o `_gestor`.
    """

    def __init__(self, env: simpy.Environment, geo: GeometriaTerminal, config: ConfigTerminal,
                 politica: PoliticaEclusagem, ctx: "Contexto", politica_berco: str = "ordem"):
        self.env, self.geo, self.config, self.politica, self.ctx = env, geo, config, politica, ctx
        self.id = geo.estrutura_id
        self.politica_berco = politica_berco
        self.bercos_livres: list[str] = list(geo.bercos)
        self.fila: list[PedidoTerminal] = []
        self._ocupantes_principal = 0
        self._fila_principal: list[simpy.Event] = []
        self._acordar: Optional[simpy.Event] = None
        self.operacoes_concluidas = 0
        self.tonelagem_movimentada_t = 0.0
        env.process(self._gestor())

    @property
    def _principal_ocupado(self) -> bool:
        """True se o ponto de espera principal tem ao menos um ocupante."""
        return self._ocupantes_principal > 0

    def _escolher_berco(self, pedido: PedidoTerminal) -> str:
        """Escolhe e remove um berço de `self.bercos_livres` conforme `self.politica_berco` ('ordem' | 'mais_proximo')."""
        if self.politica_berco == "mais_proximo":
            ref = pedido.no_espera or self.geo.esperas[0]
            berco = min(self.bercos_livres, key=lambda b: (self.geo.distancia(ref, b), b))
            self.bercos_livres.remove(berco)
            return berco
        berco = min(self.bercos_livres, key=self.geo.bercos.index)
        self.bercos_livres.remove(berco)
        return berco

    def livre(self) -> bool:
        """True se há ao menos um berço disponível e ninguém aguardando na fila."""
        return bool(self.bercos_livres) and not self.fila

    def solicitar(self, pedido: PedidoTerminal) -> None:
        """Coloca o pedido na fila do terminal e acorda `_gestor` se estiver dormindo."""
        self.fila.append(pedido)
        self._notificar()

    def _notificar(self) -> None:
        """Dispara o evento `_acordar` (se existir e ainda não tiver disparado) para despertar `_gestor`."""
        if self._acordar is not None and not self._acordar.triggered:
            self._acordar.succeed()

    def _aguardar_liberacao(self, pedido: PedidoTerminal, berco: str):
        """Mini-processo paralelo: aguarda o comboio terminar neste `berco`, devolve-o à lista e acorda `_gestor`."""
        yield pedido.liberado
        self.bercos_livres.append(berco)
        self._notificar()

    def _gestor(self):
        """Processo SimPy contínuo que distribui pedidos da fila entre os berços livres."""
        while True:
            if not self.fila or not self.bercos_livres:
                # Dorme até chegar um novo pedido OU até algum berço ocupado ser devolvido.
                self._acordar = self.env.event()
                yield self._acordar
                continue
            pedido = self.politica.escolher(self.fila, self)
            self.fila.remove(pedido)
            berco = self._escolher_berco(pedido)
            pedido.berco = berco
            self.ctx.log.registrar(self.env.now, pedido.comboio, "autorizado_terminal", self.id,
                                   berco=berco, operacao=pedido.operacao,
                                   espera_fila_s=self.env.now - pedido.chegada_s, **pedido.detalhes)
            pedido.autorizado.succeed(berco)
            self.env.process(self._aguardar_liberacao(pedido, berco))

    # -- pontos de espera (principal = capacidade 1; demais = ilimitados, com promoção) -----------
    def reservar_espera(self) -> str:
        """Reserva o ponto de espera principal (cap. 1) se livre (ou único nó existente); senão o primeiro secundário."""
        lista = self.geo.esperas
        if self._ocupantes_principal == 0 or len(lista) == 1:
            self._ocupantes_principal += 1
            return lista[0]
        return lista[1]

    def aguardar_principal(self) -> simpy.Event:
        """Inscreve um comboio no nó secundário para ser promovido ao principal assim que liberar."""
        ev = self.env.event()
        if self._ocupantes_principal == 0:
            self._ocupantes_principal += 1
            ev.succeed(self.geo.esperas[0])
        else:
            self._fila_principal.append(ev)
        return ev

    def cancelar_espera_principal(self, ev: simpy.Event) -> None:
        """Cancela a inscrição de promoção caso o comboio seja autorizado antes de ser promovido."""
        if ev in self._fila_principal:
            self._fila_principal.remove(ev)

    def liberar_espera(self, no: str) -> None:
        """Libera uma ocupação do ponto de espera principal e promove o 1º da fila secundária se houver."""
        principal = self.geo.esperas[0]
        if no != principal:
            return
        if self._ocupantes_principal > 0:
            self._ocupantes_principal -= 1
        if self._ocupantes_principal == 0 and self._fila_principal:
            prox = self._fila_principal.pop(0)
            self._ocupantes_principal += 1
            prox.succeed(principal)
