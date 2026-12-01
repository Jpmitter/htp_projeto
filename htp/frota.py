"""Modelagem da frota (Chata, Empurrador e Comboio) e estado operacional da viagem.

[AUDITORIA - DIMENSÕES] Nenhuma dimensão física é fixa aqui: o comprimento, a boca e o calado
de qualquer formação (comboio inteiro ou subgrupo de desmembramento) são calculados a partir
das peças reais (`empurrador` + matriz `linhas` de `Chata`s).

Na etapa 9 (terminais), `Chata` e `Comboio` passaram a manter também o estado vivo do agente:
capacidade (t), tonelagem embarcada (`carga_t` / `tonelagem_t`), produto, origem, destino e
contador `viagens_concluidas` — atualizados automaticamente ao passar pelos terminais.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .modelos import Dimensoes

# Placeholder de capacidade por barcaça (substituído pela coluna `capacidade_t` na aba Embarcacoes).
CAPACIDADE_CHATA_PADRAO_T = 1500.0


def distribuir_carga(chatas: list["Chata"], tonelagem_t: float) -> list[float]:
    """Distribui `tonelagem_t` de forma equilibrada entre `chatas`, sem exceder a `capacidade_t` de nenhuma."""
    n = len(chatas)
    cargas = [0.0] * n
    restante = min(max(0.0, float(tonelagem_t)), sum(c.capacidade_t for c in chatas))
    ativos = list(range(n))
    while restante > 1e-9 and ativos:
        cota = restante / len(ativos)
        prox = []
        for idx in ativos:
            folga = chatas[idx].capacidade_t - cargas[idx]
            add = min(cota, folga)
            cargas[idx] += add
            restante -= add
            if chatas[idx].capacidade_t - cargas[idx] > 1e-9:
                prox.append(idx)
        if len(prox) == len(ativos) and restante > 1e-9:
            break
        ativos = prox
    return cargas


@dataclass
class Chata:
    """Uma barcaça individual com dimensões físicas, capacidade nominal e carga atual."""
    id: str
    empresa: str
    comp_m: float
    boca_m: float
    calado_m: float                              # Calado CARREGADA (m)
    carga: Optional[str] = None                  # Produto atualmente embarcado (None quando vazia)
    destino: Optional[str] = None                # A chata preserva o próprio destino mesmo se trocar de empurrador
    calado_vazio_m: Optional[float] = None       # Calado VAZIA (m). Se None, usa `calado_m` (conservador)
    capacidade_t: float = CAPACIDADE_CHATA_PADRAO_T   # Capacidade nominal (t), lida da aba Embarcacoes
    carga_t: float = 0.0                         # Tonelagem atualmente embarcada nesta chata (atualizada no terminal)

    def calado(self, carregada: bool) -> float:
        """Retorna o calado aplicável conforme a chata esteja carregada ou vazia."""
        if carregada or self.calado_vazio_m is None:
            return self.calado_m
        return self.calado_vazio_m


@dataclass
class Empurrador:
    """Unidade propulsora do comboio."""
    id: str
    empresa: str
    comp_m: float
    # [AUDITORIA] `max_chatas=6` é um atributo informativo; atualmente não é enforçado pelo código.
    max_chatas: int = 6
    boca_m: Optional[float] = None               # None = não restringe além da largura das chatas
    calado_m: Optional[float] = None             # None = não restringe além do calado das chatas
    vel_carregado_nos: Optional[float] = None    # None = usa `Parametros.vel_carregado_nos`
    vel_vazio_nos: Optional[float] = None        # None = usa `Parametros.vel_vazio_nos`


def dimensoes_de_linhas(empurrador: "Empurrador", linhas: list[list[Chata]], carregado: bool) -> Dimensoes:
    """Calcula `(comp_m, boca_m, calado_m)` de um empurrador acoplado a `linhas` de chatas.

    Geometria física:
      - `linhas` é uma lista de filas colocadas LADO A LADO (`[[c1, c2], [c3, c4]]` = formação 2x2).
      - Comprimento = empurrador + soma dos comprimentos da MAIOR fila.
      - Boca = soma das maiores larguras de cada fila (ou a boca do empurrador, se for maior).
      - Calado = máximo entre todas as chatas (no estado carregado/vazio) e o empurrador.
    """
    linhas = [l for l in linhas if l]
    if not linhas:
        raise ValueError("sem chatas")
    comp = empurrador.comp_m + max(sum(c.comp_m for c in l) for l in linhas)
    boca = sum(max(c.boca_m for c in l) for l in linhas)
    if empurrador.boca_m is not None:
        boca = max(boca, empurrador.boca_m)
    calados = [c.calado(carregado) for l in linhas for c in l]
    if empurrador.calado_m is not None:
        calados.append(empurrador.calado_m)
    return Dimensoes(comp, boca, max(calados))


@dataclass
class Comboio:
    """Agente principal da simulação: empurrador + chatas em linhas lado a lado + estado de viagem."""
    id: str
    empurrador: Empurrador
    linhas: list[list[Chata]]
    carregado: bool = True
    posicao_no: Optional[str] = None             # Atualizado em tempo real a cada arco percorrido
    # Metadados vivos da viagem (atualizados por `executar_viagem` e `operar_terminal`)
    viagem_id: Optional[str] = None
    origem: Optional[str] = None
    destino: Optional[str] = None
    produto: Optional[str] = None
    viagens_concluidas: int = 0

    def __post_init__(self) -> None:
        """Sincroniza `carga_t` inicial das chatas com `self.carregado` ao criar o comboio."""
        chatas = [c for linha in self.linhas for c in linha]
        if self.carregado and chatas and all(c.carga_t == 0.0 for c in chatas):
            for c in chatas:
                c.carga_t = c.capacidade_t
        elif not self.carregado:
            for c in chatas:
                c.carga_t = 0.0

    @property
    def empresa(self) -> str:
        """A empresa do comboio é definida pela empresa do empurrador."""
        return self.empurrador.empresa

    def _chatas(self) -> list[Chata]:
        """Achata `self.linhas` em lista simples e garante que o comboio tenha ao menos 1 chata."""
        chatas = [c for linha in self.linhas for c in linha]
        if not chatas:
            raise ValueError(f"Comboio {self.id} sem chatas")
        return chatas

    def chatas(self) -> list[Chata]:
        """Lista plana de todas as chatas do comboio em ordem."""
        return self._chatas()

    @property
    def capacidade_t(self) -> float:
        """Capacidade nominal total do comboio (t)."""
        return sum(c.capacidade_t for c in self._chatas())

    @property
    def tonelagem_t(self) -> float:
        """Tonelagem atualmente embarcada no comboio (t)."""
        return sum(c.carga_t for c in self._chatas())

    def esvaziar(self) -> None:
        """Zera a carga de todas as chatas e marca `carregado = False`."""
        for c in self._chatas():
            c.carga_t = 0.0
            c.carga = None
        self.carregado = False

    def carregar_chata(self, chata: Chata, tonelagem_t: Optional[float] = None,
                       produto: Optional[str] = None, destino: Optional[str] = None) -> float:
        """Carrega uma barcaça individual (até `chata.capacidade_t`) e devolve a tonelagem embarcada."""
        ton = chata.capacidade_t if tonelagem_t is None else min(tonelagem_t, chata.capacidade_t)
        chata.carga_t = ton
        if produto is not None:
            chata.carga = produto
        if destino is not None:
            chata.destino = destino
        return ton

    def descarregar_chata(self, chata: Chata) -> float:
        """Descarrega uma barcaça individual (zerando `carga_t`/`carga`/`destino`) e devolve as toneladas."""
        ton = chata.carga_t if chata.carga_t > 0 else chata.capacidade_t
        chata.carga_t = 0.0
        chata.carga = None
        chata.destino = None
        return ton

    def definir_viagem(self, *, viagem_id: Optional[str] = None, origem: Optional[str] = None,
                       destino: Optional[str] = None, produto: Optional[str] = None) -> None:
        """Atualiza os metadados da viagem atual no agente comboio."""
        if viagem_id is not None:
            self.viagem_id = viagem_id
        if origem is not None:
            self.origem = origem
        if destino is not None:
            self.destino = destino
        if produto is not None:
            self.produto = produto

    def subcomboio_para_carga(self, tonelagem_t: float) -> tuple["Comboio", list[float]]:
        """Seleciona o menor nº de barcaças necessário para transportar `tonelagem_t` e devolve
        `(subcomboio, cargas_por_chata)`.

        Regras físicas (viagem parcial):
        - 1 barcaça  -> formação `1x1` (`[[c1]]`, passa inteira em eclusas e pontes);
        - 2 barcaças -> formação `1x2` (`[[c1, c2]]`, 1 coluna de ~11 m — passa inteira em eclusas e pontes);
        - 3 barcaças -> formação `2+1` (`[[c1, c2], [c3]]`, 2 colunas);
        - comboio cheio -> mantém `self.linhas` intacto.
        A carga é distribuída de forma equilibrada (respeitando `c.capacidade_t` de cada barcaça).
        """
        todas = self._chatas()
        alvo = min(max(0.0, float(tonelagem_t)), self.capacidade_t)
        if alvo >= self.capacidade_t - 1e-9 or len(todas) == 1:
            return self, distribuir_carga(todas, alvo)
        # Escolhe o menor número de barcaças (maiores primeiro em caso de capacidades distintas)
        ordenadas = sorted(enumerate(todas), key=lambda ix: (-ix[1].capacidade_t, ix[0]))
        escolhidas: list[Chata] = []
        acum = 0.0
        for _, ch in ordenadas:
            escolhidas.append(ch)
            acum += ch.capacidade_t
            if acum >= alvo - 1e-9:
                break
        n = len(escolhidas)
        if n == len(todas):
            return self, distribuir_carga(todas, alvo)
        if n == 1:
            novas_linhas = [[escolhidas[0]]]
        elif n == 2:
            novas_linhas = [[escolhidas[0], escolhidas[1]]]
        elif n == 3:
            novas_linhas = [[escolhidas[0], escolhidas[1]], [escolhidas[2]]]
        else:
            novas_linhas = [escolhidas[i:i + 2] for i in range(0, n, 2)]
        sub = Comboio(
            id=self.id, empurrador=self.empurrador, linhas=novas_linhas, carregado=False,
            posicao_no=self.posicao_no, viagem_id=self.viagem_id, origem=self.origem,
            destino=self.destino, produto=self.produto, viagens_concluidas=self.viagens_concluidas,
        )
        return sub, distribuir_carga(sub.chatas(), alvo)

    def dimensoes(self, carregado: Optional[bool] = None) -> Dimensoes:
        """Dimensões do comboio inteiro (`carregado=None` usa `self.carregado`)."""
        car = self.carregado if carregado is None else carregado
        self._chatas()
        return dimensoes_de_linhas(self.empurrador, self.linhas, car)

    def dimensoes_minimas(self, carregado: Optional[bool] = None) -> Dimensoes:
        """Menor unidade alcançável desmembrando: empurrador + 1 chata (pior caso entre as chatas).
        Usada pelo roteador: se nem isto couber no arco, não existe rota (`SemRota`)."""
        car = self.carregado if carregado is None else carregado
        chatas = self._chatas()
        comp = self.empurrador.comp_m + max(c.comp_m for c in chatas)
        boca = max(c.boca_m for c in chatas)
        if self.empurrador.boca_m is not None:
            boca = max(boca, self.empurrador.boca_m)
        calados = [c.calado(car) for c in chatas]
        if self.empurrador.calado_m is not None:
            calados.append(self.empurrador.calado_m)
        return Dimensoes(comp, boca, max(calados))
