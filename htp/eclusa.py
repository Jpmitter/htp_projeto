"""Eclusa, ponte e canal: geometria (do gpkg), configuração de tempos, fila plugável e estado da câmara.

Este módulo concentra tudo o que define a ESTRUTURA física e a FILA de eclusas, pontes e canais.
O passo a passo que o comboio executa lá dentro (aproximar, eclusar, desmembrar, reagrupar) está em
`htp/simulacao.py` (`operar_eclusa` e `operar_travessia`).

Regras operacionais modeladas:
- A estrutura é ocupada pelo comboio INTEIRO: da autorização até ele sair (incluindo todas as
  passagens de um eventual desmembramento). O próximo comboio só é autorizado depois.
- Só vai ao ponto de espera quem vai desmembrar ou encontra a estrutura ocupada/com fila.
  O nó de espera mais próximo da estrutura ("principal") tem capacidade 1; os demais são ilimitados
  (representam a espera amarrada em árvores/margem).
- A câmara de uma eclusa tem um nível atual (`"montante"` ou `"jusante"`). Se o próximo comboio
  autorizado chega do lado oposto, a câmara reposiciona vazia em paralelo com a aproximação dele.
- Eclusa de 2 câmaras (ex.: Nova Avanhandava, Três Irmãos) funciona como 1 câmara lógica: o ciclo
  soma o tempo das duas câmaras, e o canal intermediário entre elas é navegado normalmente.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Optional

import networkx as nx
import simpy

from .carregador import Grafo
from .frota import Comboio

if TYPE_CHECKING:
    from .simulacao import Contexto

# Os dois lados possíveis de acesso a uma eclusa, ponte ou canal.
LADOS = ("montante", "jusante")


def oposto(lado: str) -> str:
    """Retorna o lado contrário da estrutura: 'montante' <-> 'jusante'."""
    return "jusante" if lado == "montante" else "montante"


def lado_do_no(grafo: Grafo, no: str) -> str:
    """Descobre de qual lado da estrutura (`'montante'` ou `'jusante'`) o nó fica,
    lendo o atributo `Direcao` do nó no gpkg."""
    d = grafo.nos[no].direcao
    if d not in ("Montante", "Jusante"):
        raise ValueError(f"nó {no} sem Direcao Montante/Jusante: não dá para saber de que lado da eclusa ele fica")
    return d.lower()


# ------------------------------------------------------------------------------------------ configuração (entrada)
@dataclass
class ConfigEclusa:
    """Tempos de operação de uma eclusa (para 2 câmaras, já somados para a estrutura inteira).

    No gpkg v11, esses tempos vêm automaticamente de `nos_pontos.Ecl_Tempo_Enchimento_min`
    através de `config_eclusas_padrao`, mas continuam encapsulados aqui para permitir
    sobrescrever em testes ou cenários específicos.
    """
    estrutura_id: str
    tempo_enchimento_s: float         # enchimento/esvaziamento (nível) durante uma eclusagem (s)
    reposicionamento_s: float         # câmara vazia mudando para o outro nível (s)
    nivel_inicial: str = "jusante"    # onde a câmara começa no instante t = 0


def config_eclusas_padrao(grafo: Grafo, minutos_por_m: float = 1.0, nivel_inicial: str = "jusante") -> dict[str, ConfigEclusa]:
    """Monta o dicionário `{estrutura_id: ConfigEclusa}` para todas as eclusas do gpkg.

    Lê `Ecl_Tempo_Enchimento_min` de cada câmara (`e.camaras`) e soma (para eclusas de 2 câmaras,
    o tempo total de enchimento/esvaziamento é a soma das duas). Caso um gpkg antigo não traga esse
    campo, usa o fallback `desnivel_max_m * minutos_por_m`. Por padrão, `reposicionamento_s` usa o
    mesmo tempo do enchimento.
    """
    cfg = {}
    for e in grafo.estruturas.values():
        if e.camaras:
            if all(c.tempo_enchimento_min is not None for c in e.camaras):
                t = round(sum(c.tempo_enchimento_min for c in e.camaras) * 60, 6)
            else:
                t = round(sum(c.desnivel_max_m for c in e.camaras) * minutos_por_m * 60, 6)
            cfg[e.id] = ConfigEclusa(e.id, t, t, nivel_inicial)
    return cfg


# ------------------------------------------------------------------------------------------ geometria
class GeometriaEclusa:
    """Subgrafo interno de uma eclusa: pontas, nós de câmara, pontos de espera e distâncias.

    Tudo aqui é derivado automaticamente do `.gpkg`, sem nada digitado na mão:
    - `sub`: grafo NetworkX não-direcionado contendo apenas os arcos internos da eclusa (peso = metros);
    - `pontas`: nó de entrada/saída de cada lado (`montante` e `jusante`);
    - `cam`: nó de câmara mais próximo de cada lado (em eclusa de 1 câmara, os dois lados apontam para o mesmo nó;
      em eclusa de 2 câmaras, `cam["montante"]` é a câmara superior e `cam["jusante"]` a inferior);
    - `esperas`: lista de nós `Espera` de cada lado, ordenada do mais próximo (índice 0 = principal) ao mais distante;
    - `d_esp`: distância (m) entre a câmara e o ponto de espera principal de cada lado (usada para saber quando
      um comboio que passou inteiro libera a eclusa ao sair).
    """

    def __init__(self, grafo: Grafo, estrutura_id: str):
        est = grafo.estruturas[estrutura_id]
        self.estrutura_id = estrutura_id
        self.sub = nx.Graph()
        for nome in est.arcos:
            a = grafo.arcos[nome]
            self.sub.add_edge(a.pmi, a.pjf, w=a.extensao_m)
        nos = [grafo.nos[n] for n in est.nos]
        # Identifica as duas pontas extremas (Entrada/Saida) pelos lados Montante e Jusante.
        self.pontas = {lado: next(n.nome for n in nos if n.tipo in ("Entrada", "Saida")
                                  and (n.direcao or "").lower() == lado) for lado in LADOS}
        # Traça o caminho entre montante e jusante para ordenar as câmaras na sequência física correta.
        caminho = nx.shortest_path(self.sub, self.pontas["montante"], self.pontas["jusante"], weight="w")
        camaras = [n for n in caminho if grafo.nos[n].tipo == "Eclusa"]
        self.cam = {"montante": camaras[0], "jusante": camaras[-1]}          # nó de câmara de cada lado
        self.n_camaras = len(est.camaras)
        self.esperas: dict[str, list[str]] = {}
        self.d_esp: dict[str, float] = {}
        for lado in LADOS:
            lista = [n.nome for n in nos if n.tipo == "Espera" and (n.direcao or "").lower() == lado]
            # Ordena pela distância à câmara daquele lado: índice 0 será o ponto de espera principal (cap. 1).
            lista.sort(key=lambda e: self.distancia(self.cam[lado], e))
            self.esperas[lado] = lista
            self.d_esp[lado] = self.distancia(self.cam[lado], lista[0]) if lista else 0.0

    def caminho(self, a: str, b: str) -> list[str]:
        """Menor caminho interno (lista de nós) entre dois nós da eclusa."""
        return nx.shortest_path(self.sub, a, b, weight="w")

    def distancia(self, a: str, b: str) -> float:
        """Distância interna em metros entre dois nós da eclusa."""
        return nx.shortest_path_length(self.sub, a, b, weight="w")


class GeometriaTravessia:
    """Subgrafo interno de uma ponte ou canal (passagem exclusiva, sem câmara).

    Diferente da eclusa, pontes e canais não têm nó `Eclusa` no meio. Para descobrir qual é o
    ponto de espera principal de cada lado, procura o par `(m, j)` (um nó de espera a montante,
    outro a jusante) com a MENOR distância entre si — esses são os dois mais próximos do trecho
    restrito da ponte/canal. Os demais nós de espera daquele lado viram secundários.
    """

    def __init__(self, grafo: Grafo, estrutura_id: str):
        est = grafo.estruturas[estrutura_id]
        self.estrutura_id = estrutura_id
        self.sub = nx.Graph()
        for nome in est.arcos:
            a = grafo.arcos[nome]
            self.sub.add_edge(a.pmi, a.pjf, w=a.extensao_m)
        nos = [grafo.nos[n] for n in est.nos]
        self.pontas = {lado: next(n.nome for n in nos if n.tipo in ("Entrada", "Saida")
                                  and (n.direcao or "").lower() == lado) for lado in LADOS}
        brutas = {lado: [n.nome for n in nos if n.tipo == "Espera" and (n.direcao or "").lower() == lado] for lado in LADOS}
        # Par (montante, jusante) mais próximo entre si -> pontos de espera principais.
        m, j = min(((m, j) for m in brutas["montante"] for j in brutas["jusante"]),
                   key=lambda par: self.distancia(par[0], par[1]))
        princ = {"montante": m, "jusante": j}
        self.esperas = {}
        for lado in LADOS:
            outros = sorted((e for e in brutas[lado] if e != princ[lado]),
                            key=lambda e: self.distancia(e, princ[oposto(lado)]))
            self.esperas[lado] = [princ[lado]] + outros

    def caminho(self, a: str, b: str) -> list[str]:
        """Menor caminho interno (lista de nós) entre dois nós da ponte/canal."""
        return nx.shortest_path(self.sub, a, b, weight="w")

    def distancia(self, a: str, b: str) -> float:
        """Distância interna em metros entre dois nós da ponte/canal."""
        return nx.shortest_path_length(self.sub, a, b, weight="w")


# ------------------------------------------------------------------------------------------ fila e política
@dataclass
class Pedido:
    """Ticket colocado na fila de uma eclusa, ponte ou canal por um comboio.

    A sincronização entre o processo do comboio (`operar_eclusa` / `operar_travessia`) e o
    processo gestor da estrutura (`_gestor`) acontece por meio de dois `simpy.Event`:
    - `autorizado`: o comboio faz `yield pedido.autorizado`; o `_gestor` chama `.succeed()` quando
      chega a vez desse comboio;
    - `liberado`: o `_gestor` faz `yield pedido.liberado` e fica bloqueado até o comboio terminar
      todas as suas passagens e chamar `pedido.liberado.succeed()`.
    """
    comboio: Comboio
    lado: str                       # lado de onde o comboio chega ('montante' ou 'jusante')
    chegada_s: float                # instante de entrada na fila (para medir tempo de espera)
    autorizado: simpy.Event
    liberado: simpy.Event           # o comboio dispara quando sai inteiramente da estrutura
    rotulo: str = ""
    detalhes: dict = field(default_factory=dict)      # vai para o log de autorização (regra do arco, etc.)
    repos: Optional[simpy.Process] = None             # processo de reposicionamento da câmara, se foi necessário
    carregado: Optional[bool] = None                  # estado de carga na passagem (para políticas de fila)
    sentido: Optional[str] = None                     # 'descendo' | 'subindo' (fallback: lado=='montante' -> descendo)
    par: bool = False                                 # True em operação coordenada (há comboios nos 2 lados; 0 reposicionamento)
    duracao_estimada_s: float = 0.0                   # estimativa de ocupação usada pelo ETA com filas ao vivo (`previsao.py`)
    t_autorizado: float = 0.0                         # instante real de autorização em `_gestor`


class PoliticaEclusagem:
    """Interface (padrão Strategy) que decide QUEM é o próximo comboio autorizado na fila.

    Permite testar políticas alternativas (ex.: priorizar quem evita reposicionamento vazio,
    priorizar quem desce, etc.) sem alterar uma linha de `EstruturaComFila`, `Eclusa` ou `Terminal`.
    """

    def escolher(self, fila: list[Pedido], eclusa: "Eclusa") -> Pedido:
        raise NotImplementedError


def _sentido_pedido(p: Pedido) -> str:
    """Deduz o sentido de navegação do pedido: quem entra por montante desce o rio; por jusante sobe."""
    return p.sentido or ("descendo" if p.lado == "montante" else "subindo")


def _carregado_pedido(p: Pedido) -> bool:
    """Retorna True se o comboio do pedido está carregado nesta passagem."""
    return p.comboio.carregado if p.carregado is None else p.carregado


class PoliticaFIFO(PoliticaEclusagem):
    """Política padrão: primeiro que chegou na fila é o primeiro atendido (First-In, First-Out)."""

    def escolher(self, fila, eclusa):
        return fila[0]


class PoliticaMesmoNivel(PoliticaEclusagem):
    """Prioriza quem chega pelo lado em que a câmara JÁ está nivelada (evita reposicionamento vazio).
    Em empate (vários do mesmo lado, ou nenhum), desempata por ordem de chegada (FIFO)."""

    def escolher(self, fila, eclusa):
        nivel = getattr(eclusa, "nivel", None)
        if nivel is None:
            return fila[0]
        return min(enumerate(fila), key=lambda ix: (0 if (ix[1].par or ix[1].lado == nivel) else 1, ix[0]))[1]


class PoliticaDescendoPrimeiro(PoliticaEclusagem):
    """Prioriza comboios descendo o rio (a favor da correnteza); desempata por ordem de chegada (FIFO)."""

    def escolher(self, fila, eclusa):
        return min(enumerate(fila), key=lambda ix: (0 if _sentido_pedido(ix[1]) == "descendo" else 1, ix[0]))[1]


class PoliticaVazioDescendo(PoliticaEclusagem):
    """Prioriza comboios vazios primeiro, depois quem desce o rio, depois ordem de chegada (mesma regra da zona crítica)."""

    def escolher(self, fila, eclusa):
        return min(
            enumerate(fila),
            key=lambda ix: (0 if not _carregado_pedido(ix[1]) else 1,
                            0 if _sentido_pedido(ix[1]) == "descendo" else 1,
                            ix[0]),
        )[1]


def criar_politica_fila(nome: str) -> PoliticaEclusagem:
    """Fábrica de política de fila para eclusas e travessias a partir do nome digitado na planilha."""
    mapa = {
        "fifo": PoliticaFIFO,
        "mesmo_nivel": PoliticaMesmoNivel,
        "descendo_primeiro": PoliticaDescendoPrimeiro,
        "vazio_descendo": PoliticaVazioDescendo,
    }
    chave = (nome or "fifo").strip().lower()
    if chave not in mapa:
        raise ValueError(f"Política de fila desconhecida: {nome!r} (opções: {sorted(mapa)})")
    return mapa[chave]()


class EstruturaComFila:
    """Classe base de eclusa, ponte e canal: garante exclusividade (1 operação por vez), fila e pontos de espera.

    Como o laço SimPy `_gestor()` funciona:
    1. Assim que a estrutura é instanciada, `env.process(self._gestor())` cria um processo permanente
       em segundo plano que vive por toda a simulação.
    2. Se não há ninguém na fila, `_gestor` cria um evento `self._acordar = self.env.event()` e
       dorme em `yield self._acordar` (consumindo zero tempo de CPU).
    3. Quando um comboio chama `solicitar(pedido)`, o pedido entra em `self.fila` e `self._acordar.succeed()`
       acorda o `_gestor` no mesmo instante simulado.
    4. O `_gestor` consulta `self.politica.escolher(...)`, marca `self.ocupada = True`, dispara o gancho
       `_ao_autorizar` (na eclusa, isso já inicia o reposicionamento da câmara!), libera o comboio com
       `pedido.autorizado.succeed()` e então dorme em `yield pedido.liberado`.
    5. Só quando o comboio conclui a travessia e dispara `pedido.liberado.succeed()` o `_gestor` marca
       `self.ocupada = False` e volta ao início do `while True` para atender o próximo da fila.
    """

    def __init__(self, env: simpy.Environment, geo, politica: PoliticaEclusagem, ctx: "Contexto"):
        self.env, self.geo, self.politica, self.ctx = env, geo, politica, ctx
        self.id = geo.estrutura_id
        self.fila: list[Pedido] = []
        self.ocupada = False
        self._ocupante_comboio_id: Optional[str] = None
        self._ocupante_fim_est_s: float = 0.0
        # Contador de ocupantes do ponto de espera principal (índice 0) por lado + fila FIFO de promoção
        # de comboios que aguardam no nó secundário para avançar ao principal assim que ele ficar livre.
        self._ocupantes_principal: dict[str, int] = {lado: 0 for lado in LADOS}
        self._fila_principal: dict[str, list[simpy.Event]] = {lado: [] for lado in LADOS}
        self._acordar: Optional[simpy.Event] = None
        env.process(self._gestor())

    @property
    def _principal_ocupado(self) -> dict[str, bool]:
        """Indica se o nó de espera principal de cada lado tem ao menos um ocupante."""
        return {lado: self._ocupantes_principal[lado] > 0 for lado in LADOS}

    def _ao_autorizar(self, pedido: Pedido) -> None:
        """Gancho (hook) chamado no instante da autorização; sobrescrito em `Eclusa` para reposicionar a câmara."""

    # -- fila -------------------------------------------------------------------------------------
    def livre(self) -> bool:
        """True somente se a estrutura não está ocupada E ninguém está aguardando na fila."""
        return not self.ocupada and not self.fila

    def solicitar(self, pedido: Pedido) -> None:
        """Coloca `pedido` na fila e acorda o `_gestor` caso ele esteja dormindo."""
        self.fila.append(pedido)
        if self._acordar is not None and not self._acordar.triggered:
            self._acordar.succeed()

    def _gestor(self):
        """Processo SimPy contínuo que serializa o acesso à estrutura (1 comboio/par por vez)."""
        while True:
            if not self.fila:
                self._acordar = self.env.event()
                yield self._acordar
            pedido = self.politica.escolher(self.fila, self)
            self.fila.remove(pedido)
            self.ocupada = True
            self._ocupante_comboio_id = pedido.comboio.id
            self._ocupante_fim_est_s = self.env.now + pedido.duracao_estimada_s if pedido.duracao_estimada_s > 0 else 0.0
            pedido.t_autorizado = self.env.now
            self.ctx.log.registrar(self.env.now, pedido.comboio, "autorizado", self.id,
                                   espera_fila_s=self.env.now - pedido.chegada_s, **pedido.detalhes)
            self._ao_autorizar(pedido)
            pedido.autorizado.succeed()
            yield pedido.liberado
            self.ocupada = False
            self._ocupante_comboio_id = None
            self._ocupante_fim_est_s = 0.0

    def tempo_fila_estimado_s(self, comboio_id: str, tempo_padrao_s: float = 0.0) -> float:
        """Estima (em segundos, ao vivo em `env.now`) o atraso de fila que `comboio_id` encontrará nesta estrutura.

        Soma o tempo restante estimado do ocupante atual + o tempo estimado de cada pedido que já está
        na `self.fila` à frente de `comboio_id` (para ao encontrar o próprio `comboio_id`).
        """
        if self._ocupante_comboio_id == comboio_id:
            return 0.0
        espera = 0.0
        if self.ocupada:
            if self._ocupante_fim_est_s > self.env.now:
                espera += self._ocupante_fim_est_s - self.env.now
            elif self._ocupante_fim_est_s == 0.0 and tempo_padrao_s > 0:
                espera += 0.5 * tempo_padrao_s
        for p in self.fila:
            if p.comboio.id == comboio_id:
                break
            espera += p.duracao_estimada_s if p.duracao_estimada_s > 0 else tempo_padrao_s
        return espera

    # -- pontos de espera -------------------------------------------------------------------------
    def reservar_espera(self, lado: str) -> str:
        """Reserva um ponto de espera no `lado` informado.

        - Se o nó principal (`lista[0]`, mais próximo da estrutura, capacidade 1) está livre, ocupa-o e o devolve.
        - Se a estrutura possui apenas 1 nó de espera nesse lado (ex.: Jupiá, Porto Primavera, 9 pontes do Paraná),
          incrementa o contador `_ocupantes_principal[lado]` compartilhando `lista[0]` sem liberar antes da hora.
        - Caso contrário, devolve o secundário mais próximo (`lista[1]`, capacidade ilimitada), de onde o comboio
          poderá ser promovido ao principal via `aguardar_principal()` assim que o principal ficar livre.
        """
        lista = self.geo.esperas[lado]
        if self._ocupantes_principal[lado] == 0 or len(lista) == 1:
            self._ocupantes_principal[lado] += 1
            return lista[0]
        return lista[1]

    def aguardar_principal(self, lado: str) -> simpy.Event:
        """Inscreve um comboio que espera no nó secundário para ser promovido ao principal assim que liberar."""
        ev = self.env.event()
        if self._ocupantes_principal[lado] == 0:
            self._ocupantes_principal[lado] += 1
            ev.succeed(self.geo.esperas[lado][0])
        else:
            self._fila_principal[lado].append(ev)
        return ev

    def cancelar_espera_principal(self, lado: str, ev: simpy.Event) -> None:
        """Remove uma inscrição pendente de promoção caso o comboio seja autorizado antes de ser promovido."""
        if ev in self._fila_principal[lado]:
            self._fila_principal[lado].remove(ev)

    def liberar_espera(self, lado: str, no: str) -> None:
        """Libera uma ocupação do nó principal; se zerar e houver comboio aguardando no secundário, promove o 1º."""
        principal = self.geo.esperas[lado][0]
        if no != principal:
            return
        if self._ocupantes_principal[lado] > 0:
            self._ocupantes_principal[lado] -= 1
        if self._ocupantes_principal[lado] == 0 and self._fila_principal[lado]:
            prox = self._fila_principal[lado].pop(0)
            self._ocupantes_principal[lado] += 1
            prox.succeed(principal)



class Eclusa(EstruturaComFila):
    """Uma eclusa = uma câmara lógica (1 ou 2 câmaras físicas), com fila, nível e pontos de espera.

    Tempo de ciclo (`self.ciclo_s`):
    - `config.tempo_enchimento_s`: já corresponde à soma dos tempos de enchimento/esvaziamento de todas
      as câmaras físicas da eclusa (vindo de `Ecl_Tempo_Enchimento_min` do gpkg v11);
    - somado a `geo.n_camaras * (portão_montante + portão_jusante + amarração_montante + amarração_jusante)`,
      pois cada câmara física executa seu próprio ciclo de portões e amarrações.
    """

    def __init__(self, env: simpy.Environment, geo: GeometriaEclusa, config: ConfigEclusa,
                 politica: PoliticaEclusagem, ctx: "Contexto"):
        p = ctx.params
        self.config = config
        # por câmara física: 5+5 (portões) + 2+2 (amarrações); o enchimento já é da estrutura inteira
        fator_ench = max(0.0, float(p.eclusa_fator_enchimento))
        self.ciclo_s = config.tempo_enchimento_s * fator_ench + geo.n_camaras * (
            p.eclusa_portao_montante_s + p.eclusa_portao_jusante_s
            + p.eclusa_amarracao_montante_s + p.eclusa_amarracao_jusante_s)
        self.nivel = config.nivel_inicial
        self.ciclos = 0
        super().__init__(env, geo, politica, ctx)

    def _ao_autorizar(self, pedido: Pedido) -> None:
        """Se a câmara está no nível oposto ao lado de chegada do comboio, inicia o reposicionamento vazio
        imediatamente como um processo SimPy em paralelo (enquanto o comboio navega até a câmara).
        Em operação coordenada (`pedido.par=True`), há comboios prontos nos dois lados — `executar_par`
        inicia pelo nível em que a câmara já está, dispensando reposicionamento vazio (correção B1)."""
        if not pedido.par and self.nivel != pedido.lado:      # câmara no outro nível: reposiciona já, em paralelo
            pedido.repos = self.env.process(self.reposicionar(pedido.lado, pedido.comboio))

    def sortear_ciclo_s(self) -> float:
        """Retorna a duração de um ciclo de eclusagem (estocástica quando ativa, senão `self.ciclo_s`)."""
        base = (self.ctx.estocastico.amostrar_ciclo_eclusa_s(self.config.tempo_enchimento_s, self.geo.n_camaras,
                                                            self.ctx.params, self.ctx.rng)
                if self.ctx.estocastico is not None else self.ciclo_s)
        return self.ctx.t(base, "eclusa_ciclo")

    # -- nível da câmara --------------------------------------------------------------------------
    def reposicionar(self, lado: str, comboio: Comboio):
        """Processo SimPy: movimenta a câmara vazia até o nível `lado` (roda em paralelo com a aproximação)."""
        if self.nivel == lado:
            return
        base = (self.ctx.estocastico.amostrar_reposicionamento_s(self.config.reposicionamento_s,
                                                                 self.ctx.params, self.ctx.rng)
                if self.ctx.estocastico is not None
                else self.config.reposicionamento_s * max(0.0, float(self.ctx.params.eclusa_fator_enchimento)))
        dur = self.ctx.t(base, "eclusa_reposicionamento")
        self.ctx.log.registrar(self.env.now, comboio, "inicio_reposicionamento", self.id, de=self.nivel, para=lado,
                               duracao_s=dur)
        yield self.env.timeout(dur)
        self.nivel = lado


class Travessia(EstruturaComFila):
    """Ponte ou canal: passagem exclusiva (fila e pontos de espera idênticos à eclusa), mas sem câmara."""

    def __init__(self, env: simpy.Environment, geo: GeometriaTravessia, politica: PoliticaEclusagem, ctx: "Contexto"):
        super().__init__(env, geo, politica, ctx)
