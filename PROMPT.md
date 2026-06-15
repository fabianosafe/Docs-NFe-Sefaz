# Prompt — Executar o scraper de documentação NF-e

Cole o texto abaixo para um agente de código (Claude Code, Cursor, etc.) com acesso
a terminal nesta pasta. Ele instala as dependências, baixa os documentos da SEFAZ
e converte os PDFs para Markdown.

---

Você está na raiz do repositório `Docs-NFe-Sefaz`, que contém dois scripts Python:
`baixar_documentos_nfe.py` (scraper do portal da SEFAZ) e `converter_documentos_nfe.py`
(PDF → Markdown + extração de ZIPs).

Execute, nesta ordem:

1. **Ambiente**: se ainda não existir, crie um virtualenv e instale as dependências:
   ```bash
   python -m venv .venv && source .venv/bin/activate
   pip install -r requirements.txt
   ```

2. **Baixar** a documentação completa do portal:
   ```bash
   python baixar_documentos_nfe.py
   ```
   Se quiser apenas seções específicas, use `--secao manuais notas-tecnicas`
   (opções: `manuais`, `esquemas-xml`, `notas-tecnicas`, `informes-tecnicos`, `diversos`).

3. **Converter** os PDFs baixados para Markdown e extrair os ZIPs:
   ```bash
   python converter_documentos_nfe.py
   ```

4. **Reportar** ao final:
   - Quantos arquivos foram baixados / pulados / renomeados (resumo do passo 2).
   - Quantos PDFs foram convertidos e ZIPs extraídos (resumo do passo 3).
   - O caminho final: `sefaz-documentos/convertidos/`.

Regras:
- Os dois scripts são **idempotentes**: ao rodar de novo, só pegam novidades. Não use
  `--forcar` a menos que eu peça explicitamente um reprocessamento total.
- Se uma seção retornar zero itens ou der erro de rede, continue as demais e reporte
  no resumo final — não aborte tudo.
- Não edite os scripts; apenas execute. Se algo falhar de forma reproduzível, descreva
  o erro exato e proponha a correção antes de alterar qualquer arquivo.
- O conteúdo baixado (`sefaz-documentos/`) é ignorado pelo git — não tente commitá-lo.
