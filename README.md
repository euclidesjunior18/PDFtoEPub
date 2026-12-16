---
title: PDFtoEPUB Kindle Converter
emoji: 📚
colorFrom: blue
colorTo: yellow
sdk: docker
app_port: 7860
pinned: false
---

# PDFtoEPUB — Conversor de PDF para EPUB (Kindle Ready + OCR)

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![Flask](https://img.shields.io/badge/Flask-MVC-000000?logo=flask&logoColor=white)
![EPUB](https://img.shields.io/badge/EPUB-3%20%2F%20Kindle%20Ready-D97706)
![OCR](https://img.shields.io/badge/OCR-RapidOCR%20PP--OCRv5-1F4E79)
![Docker](https://img.shields.io/badge/Deploy-Docker%20%7C%20Render%20%7C%20Railway-2496ED?logo=docker&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-15803D)

Aplicação web em **Python** estruturada no padrão **MVC (Model-View-Controller)** para converter arquivos **PDF** — inclusive **PDFs escaneados e páginas com texto em imagem (OCR)** — em arquivos **EPUB 100% compatíveis com Amazon Kindle**, Send to Kindle e Calibre.

---

## Principais Recursos

- **Interface Web Moderna no Navegador:** upload por arrastar-e-soltar (*drag & drop*) ou seletor de arquivo, opções configuráveis e botão de download imediato ao concluir.
- **Barra de Progresso em Tempo Real (SSE):** acompanha o upload e cada etapa da conversão página a página via *Server-Sent Events* (com *fallback* automático por polling JSON).
- **OCR Integrado sem Dependências Externas:** utiliza **RapidOCR (ONNX Runtime + PP-OCRv5 Latino)** com suporte a português (`á, ã, ç, é, ó`), inglês e outros idiomas latinos — funciona direto com `pip install`, sem precisar instalar Tesseract no sistema operacional.
  - **Modo Automático:** extrai texto nativo onde existe e aplica OCR automaticamente em páginas escaneadas ou com fontes corrompidas.
  - **Modo Forçar OCR:** ideal para livros digitalizados ou documentos totalmente em imagem.
  - **OCR em Imagens Embutidas (opcional):** extrai textos presentes dentro de figuras em páginas híbridas.
- **100% Otimizado para Amazon Kindle:**
  - Estrutura EPUB válida (`mimetype` não comprimido na primeira entrada, `META-INF/container.xml`, metadados Dublin Core).
  - Navegação dupla (**EPUB3 `nav.xhtml` + EPUB2 `toc.ncx`**) com sumário clicável.
  - **Capa RGB JPEG** gerada da 1ª página e registrada nos metadados EPUB2 e EPUB3 para aparecer corretamente na biblioteca do Kindle.
  - **CSS reflutável seguro:** respeita a fonte escolhida no Kindle (Bookerly, Ember, OpenDyslexic), o controle de tamanho da letra, margens e os temas Claro, Sépia e Escuro.
  - **Reflow inteligente:** ordenação multi-coluna (revistas e artigos), junção de capitulares (*drop caps*), remoção de hifens de quebra de linha, limpeza de cabeçalhos/rodapés repetitivos e validação estrita de XHTML com `lxml`.
- **Pronto para Deploy:** inclui `wsgi.py`, `Dockerfile`, `Procfile`, `render.yaml`, endpoint `/health` e limpeza automática de arquivos temporários por TTL.

---

## Arquitetura MVC

```text
PDFtoEPub/
├── app/
│   ├── __init__.py                     # Application Factory (create_app)
│   ├── config.py                       # Configurações por variáveis de ambiente
│   ├── models/                         # [M] Modelos de dados e estado
│   │   ├── epub_options.py             # Opções validadas de conversão e OCR
│   │   └── conversion_job.py           # Estado da tarefa, progresso e estatísticas
│   ├── services/                       # Serviços de domínio
│   │   ├── ocr_service.py              # Motor RapidOCR Latino (ONNX) + reconstrução de parágrafos
│   │   ├── pdf_analyzer.py             # PyMuPDF: colunas, cabeçalhos, imagens, capa, TOC e OCR híbrido
│   │   ├── epub_builder.py             # Montagem EPUB3/EPUB2 Kindle-ready + validação XML
│   │   └── job_manager.py              # Pool assíncrono, eventos SSE e limpeza automática
│   ├── controllers/                    # [C] Controllers / Blueprints HTTP
│   │   ├── main_controller.py          # Rotas da interface web (/) e healthcheck (/health)
│   │   └── conversion_controller.py    # API (/api/convert, /api/jobs/<id>/stream, /download)
│   └── views/                          # [V] Templates Jinja2 e assets estáticos
│       ├── templates/
│       │   ├── base.html
│       │   └── index.html
│       └── static/
│           ├── css/style.css
│           └── js/app.js
├── tests/                              # Testes automatizados (texto, OCR, Kindle EPUB, API MVC)
├── run.py                              # Inicialização local
├── wsgi.py                             # Entrypoint WSGI (Gunicorn / Waitress)
├── requirements.txt                    # Dependências Python
├── Dockerfile                          # Container pronto para produção
├── Procfile                            # Deploy PaaS (Railway / Heroku / Render)
├── render.yaml                         # Blueprint de deploy no Render
└── .env.example                        # Exemplo de variáveis de ambiente
```

---

## Instalação e Execução Local

### 1. Clonar o repositório e criar o ambiente virtual

**Windows (PowerShell):**
```powershell
git clone https://github.com/euclidesjunior18/PDFtoEPub.git
cd PDFtoEPub
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

**Linux / macOS:**
```bash
git clone https://github.com/euclidesjunior18/PDFtoEPub.git
cd PDFtoEPub
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Iniciar o servidor web

Modo desenvolvimento:
```bash
python run.py
```

Modo produção local no Windows (Waitress):
```powershell
waitress-serve --host=127.0.0.1 --port=5000 --threads=4 wsgi:app
```

Modo produção Linux/macOS (Gunicorn):
```bash
gunicorn wsgi:app --workers 1 --threads 4 --timeout 300 --bind 0.0.0.0:5000
```

Acesse no navegador: **http://127.0.0.1:5000**

---

## Testes Automatizados

A suíte de testes cobre:
- Conversão de PDF com texto nativo e validação estrutural completa do EPUB para Kindle (`mimetype`, `container.xml`, OPF, capa, `toc.ncx`, `nav.xhtml`, XML bem-formado e CSS reflutável).
- Conversão de **PDF 100% em imagem (escaneado)** comprovando a leitura via OCR em português com acentuação.
- Conversão real usando o arquivo `MagPi86.pdf` presente na pasta do projeto.
- Fluxo HTTP MVC completo (`GET /`, `GET /health`, `POST /api/convert`, `GET /api/jobs/<id>`, `GET /api/jobs/<id>/download`).

Para executar:
```bash
pytest -v
```

---

## Deploy em Produção

> **Nota importante de arquitetura:** como o acompanhamento em tempo real (SSE) e o download usam estado de jobs em memória local, execute sempre com `--workers 1 --threads 4` (já configurado no `Dockerfile` e no `Procfile`).

### Docker
```bash
docker build -t pdftoepub-kindle .
docker run -p 8000:8000 -e SECRET_KEY="sua-chave-secreta" pdftoepub-kindle
```
O `Dockerfile` já baixa previamente os modelos ONNX do RapidOCR durante o build, garantindo inicialização rápida em produção.

### Render (One-Click Blueprint)
1. Suba o repositório no GitHub.
2. No painel do [Render](https://render.com), selecione **New -> Blueprint** e aponte para o repositório (`render.yaml` será detectado automaticamente).

### Railway / Fly.io / Heroku
O projeto já inclui `Dockerfile` e `Procfile` compatíveis com a variável de porta dinâmica `$PORT` e healthcheck em `/health`.

---

## Variáveis de Ambiente

Veja [`.env.example`](.env.example) para a lista completa:

| Variável | Padrão | Descrição |
|---|---|---|
| `SECRET_KEY` | `dev-...` | Chave secreta da aplicação Flask |
| `PORT` | `5000` (local) / `8000` (Docker) | Porta HTTP do servidor |
| `MAX_UPLOAD_MB` | `100` | Tamanho máximo do PDF enviado (em MB) |
| `MAX_WORKERS` | `2` | Número máximo de conversões simultâneas |
| `JOB_TTL_SECONDS` | `3600` | Tempo de retenção dos EPUBs antes da remoção automática |
| `OCR_DPI` | `200` | Resolução de renderização (DPI) usada no OCR |
| `MAX_IMAGE_WIDTH` | `1200` | Largura máxima (px) das imagens otimizadas para Kindle |
| `MAX_IMAGE_HEIGHT` | `1600` | Altura máxima (px) das imagens/capa para Kindle |

---

## Como enviar o EPUB para o seu Kindle

1. **Send to Kindle (Web — recomendado):** acesse [amazon.com.br/sendtokindle](https://www.amazon.com.br/sendtokindle) e arraste o `.epub` gerado. A Amazon sincroniza automaticamente com seu Kindle mantendo capa, sumário e ajustes de fonte/tema.
2. **App Kindle (Android / iOS):** compartilhe o arquivo `.epub` diretamente com o aplicativo Kindle.
3. **Calibre (USB):** importe o `.epub` no Calibre e envie ao dispositivo via cabo USB.

---

## Licença

Distribuído sob a licença **MIT**. Veja [`LICENSE`](LICENSE) para mais detalhes.
