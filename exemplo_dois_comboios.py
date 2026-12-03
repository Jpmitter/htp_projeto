"""Cenário didático com APENAS 2 comboios (LDC_A1 e LDC_A2) para conferir o passo a passo sem o ruído de 17 comboios.

Demanda: 24.000 t de soja (LDC, São Simão -> Pederneiras) = 2 viagens cheias de 6.000 t por comboio.
Gera `saidas/dois_comboios_<coord>.xlsx`, `..._resumo.txt` e `....txt` (log completo).

Uso:
    python exemplo_dois_comboios.py              # com coordenação
    python exemplo_dois_comboios.py --sem-coord
"""
import sys

from openpyxl import load_workbook

from exemplo_demanda_2025 import _gpkg_mais_recente
from exemplo_passo_a_passo import exportar_passo_a_passo
from htp import carregar_entrada, carregar_grafo, criar_planilha_modelo, preencher_aba_demanda, rodar_entrada
from htp.frota_padrao import (CALADO_CARREGADA_PADRAO_M, CHATA_BOCA_M, CHATA_CALADO_VAZIA_M, CHATA_COMP_M,
                              EMPURRADOR_BOCA_M, EMPURRADOR_CALADO_M, EMPURRADOR_COMP_M)

if __name__ == "__main__":
    from pathlib import Path
    coord = "--sem-coord" not in sys.argv
    grafo = carregar_grafo(_gpkg_mais_recente())
    Path("saidas").mkdir(exist_ok=True)
    xlsx = "saidas/entrada_dois_comboios.xlsx"
    criar_planilha_modelo(xlsx, grafo)
    wb = load_workbook(xlsx)
    ws = wb["Embarcacoes"]
    ws.delete_rows(2, ws.max_row)
    ws.append(["empurrador", "EMP_PADRAO", EMPURRADOR_COMP_M, EMPURRADOR_BOCA_M, EMPURRADOR_CALADO_M,
               None, None, None, None, "empurrador padrão"])
    ws.append(["chata", "CHATA_1500", CHATA_COMP_M, CHATA_BOCA_M, CALADO_CARREGADA_PADRAO_M,
               CHATA_CALADO_VAZIA_M, 1500.0, None, None, "barcaça 1.500 t"])
    wc = wb["Comboios"]
    wc.delete_rows(2, wc.max_row)
    wc.append(["LDC_A", "LDC", 2, "EMP_PADRAO", "CHATA_1500;CHATA_1500", "CHATA_1500;CHATA_1500", None, None])
    wb["Viagens"].delete_rows(2, wb["Viagens"].max_row)
    wb.save(xlsx)
    preencher_aba_demanda(xlsx, [{
        "mes": 2, "origem": "Terminal LDC Sao Simao", "destino": "Terminal LDC Pederneiras",
        "produto": "Soja", "volume_t": 24000.0, "empresa": "LDC", "observacao": "2 comboios x 2 viagens cheias",
    }])

    ctx = rodar_entrada(grafo, carregar_entrada(xlsx, grafo), coordenacao=coord,
                        partida_escalonada=("--escalonar" in sys.argv))
    nome = "com_coordenacao" if coord else "sem_coordenacao"
    exportar_passo_a_passo(ctx, f"saidas/dois_comboios_{nome}", f"2 comboios LDC — {nome}")
    k = ctx.kpis()
    print(f"Duração: {k['geral']['tempo_total_h'] / 24:.1f} dias | entregue: {k['demanda']['volume_entregue_t']:,.0f} t")
