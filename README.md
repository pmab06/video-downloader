# Video Downloader

Baixador de vídeos leve para Windows (YouTube, Twitter/X e Instagram), feito em Python com tkinter e [yt-dlp](https://github.com/yt-dlp/yt-dlp).

## Recursos

- **Colagem automática:** detecta links de vídeo copiados para a área de transferência e cola no campo de link.
- **Notificação do Windows** com o link, a pasta de destino e os botões **Baixar** e **Baixar MP3**.
- **MP4 ou MP3:** escolha da qualidade (melhor, 1080p, 720p, 480p, só áudio) ou conversão para MP3 a 192 kbps.
- **Pastas por formato:** uma pasta padrão para vídeos e outra para áudios, lembradas entre as sessões.
- **Segundo plano:** fica na bandeja do sistema só monitorando a área de transferência (cerca de 6 MB de RAM física e CPU praticamente zero).
- **Botão "Atualizar yt-dlp"** para manter os sites funcionando.

## Baixar o .exe

Na página de [Releases](https://github.com/pmab06/video-downloader/releases) tem o programa pronto, sem precisar instalar Python, em dois formatos:

- **`VideoDownloader.zip` (recomendado):** extraia a pasta onde quiser e abra o `VideoDownloader.exe` de dentro dela. Abre em cerca de 1,5 s.
- **`VideoDownloader.exe`:** um arquivo só, mas a cada abertura ele se descompacta numa pasta temporária, o que leva de 15 a 35 s (inclusive ao iniciar junto com o Windows).

No .exe, o botão "Atualizar yt-dlp" baixa a versão mais recente do yt-dlp direto do PyPI para `%APPDATA%\VideoDownloader\yt-dlp`, sem precisar de uma release nova; se essa versão não carregar, o programa volta a usar a que veio embutida. Para limpar, basta apagar essa pasta.

A cada push na branch `main`, a action `.github/workflows/release.yml` compila o .exe com PyInstaller e publica uma release com a tag `build-N`. O desenvolvimento acontece na branch `dev`; para publicar, faça o merge de `dev` em `main`.

Também dá para rodar manualmente pela aba **Actions** → **Release** → **Run workflow**.

## Requisitos

Para rodar a partir do código:


- Windows 10/11
- Python 3.10 ou mais recente
- Opcional: [Node.js](https://nodejs.org/) ou [Deno](https://deno.com/), que o yt-dlp usa para liberar todos os formatos do YouTube

O ffmpeg vem junto pelo pacote `imageio-ffmpeg`; não é preciso instalar à parte.

## Como usar

1. Clone ou baixe este repositório.
2. Dê dois cliques em `Iniciar.bat`. Na primeira vez ele instala as dependências de `requirements.txt`.
3. Copie um link de vídeo: ele aparece no campo e numa notificação.

Para abrir direto em segundo plano, use `Iniciar em segundo plano.bat`. Para iniciar junto com o Windows, coloque um atalho para esse arquivo na pasta `shell:startup` (Win+R).

Também dá para rodar manualmente:

```bash
pip install -r requirements.txt
python app.py              # com janela
python app.py --background # direto na bandeja
```

As configurações ficam em `%APPDATA%\VideoDownloader\config.json`.

## Aviso

Use apenas para baixar conteúdo que você tem direito de baixar, respeitando os termos de uso de cada plataforma.
