"""Frota-padrão de conveniência para exemplos, testes e geração inicial da planilha modelo.

[AUDITORIA - HARDCODE DE FÁBRICA] Estas constantes refletem as dimensões típicas informadas
para o estudo (2x2 = 137,38 m x 21,34 m). Na simulação real via `entrada_simulacao.xlsx`,
todas as dimensões e capacidades vêm da aba `Embarcacoes` — este módulo não impõe nada.
"""
from __future__ import annotations

from .frota import CAPACIDADE_CHATA_PADRAO_T, Chata, Comboio, Empurrador

CHATA_COMP_M = 59.44
CHATA_BOCA_M = 10.67
CHATA_CALADO_VAZIA_M = 0.45          # Informado 0,42 a 0,45 m: adota o maior (conservador)
CALADO_CARREGADA_PADRAO_M = 2.7      # Limite da norma na rota São Simão-Pederneiras (2,8 m não tem rota)
CHATA_CAPACIDADE_T = CAPACIDADE_CHATA_PADRAO_T   # Placeholder (substituir na aba Embarcacoes)
EMPURRADOR_COMP_M = 18.50
EMPURRADOR_BOCA_M = 8.50
EMPURRADOR_CALADO_M = 2.20           # Empurrador tem calado constante (dita o calado do comboio vazio)


def chata_padrao(id: str, empresa: str, calado_carregada_m: float = CALADO_CARREGADA_PADRAO_M,
                 capacidade_t: float = CHATA_CAPACIDADE_T) -> Chata:
    """Instancia uma `Chata` com as dimensões de referência."""
    return Chata(id, empresa, CHATA_COMP_M, CHATA_BOCA_M, calado_carregada_m, calado_vazio_m=CHATA_CALADO_VAZIA_M,
                 capacidade_t=capacidade_t)


def empurrador_padrao(id: str, empresa: str, **velocidades) -> Empurrador:
    """Instancia um `Empurrador` de referência (`**velocidades` repassa velocidades customizadas se informadas)."""
    return Empurrador(id, empresa, EMPURRADOR_COMP_M, boca_m=EMPURRADOR_BOCA_M, calado_m=EMPURRADOR_CALADO_M,
                      **velocidades)


def comboio_padrao(id: str, empresa: str = "EmpA", linhas: int = 2, chatas_por_linha: int = 2,
                   carregado: bool = True, calado_carregada_m: float = CALADO_CARREGADA_PADRAO_M,
                   capacidade_chata_t: float = CHATA_CAPACIDADE_T) -> Comboio:
    """Monta um `Comboio` grade `linhas` x `chatas_por_linha` (padrão 2x2 = 137,38 x 21,34 m, 6000 t)."""
    chatas = [[chata_padrao(f"{id}-c{i}{j}", empresa, calado_carregada_m, capacidade_chata_t)
               for j in range(chatas_por_linha)]
              for i in range(linhas)]
    return Comboio(id, empurrador_padrao(f"{id}-E", empresa), chatas, carregado=carregado)
