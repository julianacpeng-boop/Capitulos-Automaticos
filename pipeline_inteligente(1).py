"""Fluxo independente de cortes narrativos. Use apenas vídeos autorizados."""
import argparse
import asyncio
import json
import math
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import urlparse


def run(*args):
    subprocess.run([str(a) for a in args], check=True)


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def chapter(value):
    if not re.fullmatch(r'[1-9]\d{0,5}', str(value)):
        raise ValueError('Informe apenas o número do capítulo, por exemplo 114.')
    return f'capitulo_{value}_inteligente'


def parse_link(link):
    u = urlparse(link.strip())
    if u.scheme != 'https' or u.hostname not in ('t.me', 'telegram.me'):
        raise ValueError('Use https://t.me/canal/123 ou https://t.me/c/123/456.')
    parts = u.path.strip('/').split('/')
    if len(parts) == 3 and parts[0] == 'c' and all(p.isdigit() for p in parts[1:]):
        return int('-100' + parts[1]), int(parts[2])
    if len(parts) == 3 and parts[0] == 's':
        parts = parts[1:]
    if len(parts) == 2 and re.fullmatch(r'[A-Za-z0-9_]+', parts[0]) and parts[1].isdigit():
        return parts[0], int(parts[1])
    raise ValueError('Link de mensagem não reconhecido.')


async def download(link, target):
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    entity, message_id = parse_link(link)
    client = TelegramClient(StringSession(os.environ['TELEGRAM_SESSION']),
                            int(os.environ['TELEGRAM_API_ID']), os.environ['TELEGRAM_API_HASH'])
    await client.connect()
    try:
        if not await client.is_user_authorized():
            raise ValueError('Sessão Telegram inválida.')
        msg = await client.get_messages(entity, ids=message_id)
        if not msg or not msg.file or not (msg.file.mime_type or '').startswith('video/'):
            raise ValueError('Mensagem sem vídeo ou conta sem acesso ao canal.')
        result = await msg.download_media(file=str(target))
        if not result or not target.is_file():
            raise ValueError('Download do vídeo não concluído.')
    finally:
        await client.disconnect()


def probe(path):
    return json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_format', '-show_streams', '-of', 'json', str(path)]))


def prepare(args):
    from faster_whisper import WhisperModel
    name = chapter(args.capitulo)
    work = Path('trabalho') / name
    review = Path('saida') / name / 'revisao'
    work.mkdir(parents=True, exist_ok=True)
    review.mkdir(parents=True, exist_ok=True)
    original, converted = work / 'original.mp4', work / 'convertido_4x3.mp4'
    audio = work / 'audio.wav'
    asyncio.run(download(args.link, original))
    metadata = probe(original)
    if not all(any(s['codec_type'] == kind for s in metadata['streams']) for kind in ('video', 'audio')):
        raise ValueError('O arquivo precisa conter vídeo e áudio.')
    run('ffmpeg', '-y', '-v', 'error', '-i', original, '-vn', '-ac', '1', '-ar', '16000', audio)
    model = WhisperModel('small', device='cpu', compute_type='int8', cpu_threads=4)
    stream, _ = model.transcribe(str(audio), language='pt', beam_size=5, vad_filter=True, word_timestamps=True)
    segments = []
    for i, seg in enumerate(stream, 1):
        segments.append({'id': i, 'start': round(seg.start, 3), 'end': round(seg.end, 3),
                         'text': seg.text.strip(), 'words': [
                             {'start': round(w.start, 3), 'end': round(w.end, 3), 'word': w.word}
                             for w in (seg.words or []) if w.start is not None and w.end is not None]})
    if not segments:
        raise ValueError('Nenhuma fala identificada. Verifique o áudio.')
    run('ffmpeg', '-y', '-v', 'error', '-i', original, '-vf', 'scale=1280:960,setsar=1',
        '-c:v', 'libx264', '-preset', 'ultrafast', '-crf', '23', '-c:a', 'aac', '-movflags', '+faststart', converted)
    duration = round(float(probe(converted)['format']['duration']), 3)
    manifest = {'capitulo': int(args.capitulo), 'execucao': os.getenv('GITHUB_RUN_ID', 'local'), 'duracao': duration}
    write_json(work / 'manifesto.json', manifest)
    write_json(review / 'transcricao.json', dict(manifest, segmentos=segments))
    write_json(review / 'textos_modelo.json', dict(manifest, cenas={}))
    (review / 'transcricao.txt').write_text('\n'.join(
        f"{s['id']:04d} | {s['start']:.3f}s - {s['end']:.3f}s | {s['text']}" for s in segments) + '\n', encoding='utf-8')
    (review / 'instrucoes.txt').write_text('''Entregue textos/capitulo_N_inteligente.json com capitulo, execucao, duracao e cenas.
Cada chave cena_01, cena_02, ... deve conter inicio, fim (segundos absolutos), capa_segundos (segundos relativos), titulo, pergunta, legenda, hashtags.
Cortes contínuos e cronológicos de 15 a 60 segundos; primeiro início zero, último fim igual a duracao.
Não descarte nem duplique trechos. Reorganize os limites vizinhos quando a transição cair antes dos 15s.
Priorize mudança de assunto, núcleos narrativos, discussão, confusão, revelação no início e suspense no final. Respeite falas completas quando possível.
Capa: instante relativo de 0 até antes de duracao_da_cena - 7s. Reserve margem de 0,10s para a pergunta.
Exatamente quatro hashtags distintas, incluindo #CumplicesDeUmResgate; emojis em aproximadamente metade dos títulos.
A escolha da capa pela transcrição é narrativa, não confirmação visual. Não invente fatos ou personagens.
''', encoding='utf-8')
    original.unlink()
    audio.unlink()
    print(f'Preparação concluída: {len(segments)} segmentos; {duration:.3f}s; execução {manifest["execucao"]}.')


def ms(value, label):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f'{label}: informe um número finito em segundos.')
    result = round(value * 1000)
    if abs(value * 1000 - result) > 0.00001:
        raise ValueError(f'{label}: use no máximo três casas decimais.')
    return result


def validate_plan(texts, manifest):
    if texts.get('capitulo') != manifest['capitulo'] or str(texts.get('execucao')) != str(manifest['execucao']):
        raise ValueError('JSON pertence a outro capítulo ou execução.')
    total = ms(manifest['duracao'], 'duração total')
    if ms(texts.get('duracao'), 'duração do JSON') != total:
        raise ValueError('Duração total divergente do manifesto.')
    entries = texts.get('cenas')
    if not isinstance(entries, dict) or not entries:
        raise ValueError('Preencha as cenas do plano narrativo.')
    expected = [f'cena_{i:02d}' for i in range(1, len(entries)+1)]
    if set(expected) != set(entries):
        raise ValueError('Numere as cenas consecutivamente: cena_01, cena_02 etc.')
    # Sem trechos_omitidos, preserva a validação contínua original.
    omissions = texts.get('trechos_omitidos', [])
    if not isinstance(omissions, list):
        raise ValueError('trechos_omitidos deve ser uma lista.')
    declared = []
    for i, item in enumerate(omissions, 1):
        if not isinstance(item, dict) or not isinstance(item.get('motivo'), str) or not item['motivo'].strip():
            raise ValueError(f'Trecho omitido {i}: informe início, fim e motivo.')
        a = ms(item.get('inicio'), f'omissão {i}.inicio')
        b = ms(item.get('fim'), f'omissão {i}.fim')
        if not 0 <= a < b <= total:
            raise ValueError(f'Trecho omitido {i}: limites inválidos.')
        declared.append((a, b))
    if declared != sorted(declared) or any(b > c for (_, b), (c, _) in zip(declared, declared[1:])):
        raise ValueError('Trechos omitidos devem estar ordenados e sem sobreposição.')
    gaps = []
    previous, scenes = 0, []
    for name in expected:
        e = entries[name]
        if not isinstance(e, dict):
            raise ValueError(f'{name}: objeto inválido.')
        start, end, cover = (ms(e.get(k), f'{name}.{k}') for k in ('inicio', 'fim', 'capa_segundos'))
        length = end-start
        if start < previous or end > total or not 15000 <= length <= 60000:
            raise ValueError(f'{name}: lacuna, sobreposição, fim fora do capítulo ou duração fora de 15–60s.')
        if start > previous:
            gaps.append((previous, start))
        if not 0 <= cover <= length-7100:
            raise ValueError(f'{name}: capa_segundos deve ser relativo e anterior à pergunta (margem de 0,10s).')
        if not all(isinstance(e.get(k), str) and e[k].strip() for k in ('titulo', 'pergunta', 'legenda')):
            raise ValueError(f'{name}: preencha título, pergunta e legenda.')
        tags = e.get('hashtags')
        if not isinstance(tags, list) or len(tags) != 4 or not all(isinstance(t, str) and re.fullmatch(r'#[\w]+', t.strip()) for t in tags):
            raise ValueError(f'{name}: informe exatamente quatro hashtags válidas.')
        normalized = [t.strip().casefold() for t in tags]
        if len(set(normalized)) != 4 or '#cumplicesdeumresgate' not in normalized:
            raise ValueError(f'{name}: quatro hashtags distintas, incluindo #CumplicesDeUmResgate.')
        scenes.append(dict(e, cena=name, inicio=start/1000, fim=end/1000, capa_segundos=cover/1000,
                           hashtags=[t.strip() for t in tags]))
        previous = end
    if previous < total:
        gaps.append((previous, total))
    if gaps != declared:
        raise ValueError('Lacunas não correspondem exatamente aos trechos_omitidos declarados. Sem omissões, o capítulo deve ser contínuo.')
    return scenes


def choose(spec, available):
    if spec.strip().lower() == 'todas':
        return available
    numbers = set()
    for part in spec.split(','):
        if not re.fullmatch(r'\s*\d+(\s*-\s*\d+)?\s*', part):
            raise ValueError('Use todas, 1,3,5 ou 1-10.')
        bounds = [int(v) for v in part.split('-')]
        if not 1 <= bounds[0] <= bounds[-1] <= len(available):
            raise ValueError('Cena ou intervalo inválido.')
        numbers.update(range(bounds[0], bounds[-1]+1))
    return [s for i, s in enumerate(available, 1) if i in numbers]


def panel(text, path, font_path):
    from PIL import Image, ImageDraw, ImageFont
    from pilmoji import Pilmoji
    from pilmoji.source import EmojiCDNSource
    EmojiCDNSource.STYLE = 'apple'
    img = Image.new('RGBA', (1020, 190), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((10, 10, 1010, 180), radius=45, fill=(0, 0, 0, 60))
    draw.rounded_rectangle((0, 0, 1000, 170), radius=45, fill='white', outline=(230, 230, 230), width=3)
    with Pilmoji(img, source=EmojiCDNSource) as renderer:
        for size in range(37, 11, -2):
            font = ImageFont.truetype(font_path, size)
            lines, line = [], ''
            too_wide = False
            for word in text.split():
                too_wide |= renderer.getsize(word, font=font)[0] > 920
                candidate = (line + ' ' + word).strip()
                if line and renderer.getsize(candidate, font=font)[0] > 920:
                    lines.append(line)
                    line = word
                else:
                    line = candidate
            lines.append(line)
            heights = [renderer.getsize(line, font=font)[1] for line in lines]
            total = sum(heights) + (len(lines)-1)*10
            if not too_wide and total <= 115 and len(lines) <= 2:
                break
        else:
            raise ValueError('Pergunta longa demais. Reduza o texto.')
        y = (170-total-35)/2
        for line, h in zip(lines, heights):
            x = (1000-renderer.getsize(line, font=font)[0])/2
            renderer.text((x, y), line, font=font, fill='black')
            y += h+10
        subfont = ImageFont.truetype(font_path, 25)
        subtext = 'Fala nos comentários'
        draw.text(((1000-draw.textlength(subtext, font=subfont))/2, y), subtext, font=subfont, fill=(220, 0, 0))
    img.save(path)


def upload_scene(final, name):
    dest = f'destino:saida/{name}'
    for file in (final, final.with_suffix('.txt')):
        run('rclone', 'copyto', file, f'{dest}/{file.name}', '--retries', '3', '--low-level-retries', '10', '--stats', '1m')
    run('rclone', 'check', final.parent, dest, '--include', final.name, '--include', final.with_suffix('.txt').name, '--one-way')
    print(f'Enviados e conferidos: {final.name} e TXT.', flush=True)


def load_plan(args):
    name = chapter(args.capitulo)
    work = Path('trabalho') / name
    manifest = read_json(work/'manifesto.json')
    if manifest['capitulo'] != int(args.capitulo):
        raise ValueError('Pacote de outro capítulo.')
    if args.execucao and str(manifest['execucao']) != str(args.execucao):
        raise ValueError('Pacote de outra execução.')
    texts = read_json(Path('textos') / f'{name}.json')
    scenes = validate_plan(texts, manifest)
    return name, work, manifest, choose(args.cenas, scenes)


def finish(args):
    from PIL import Image
    name, work, manifest, scenes = load_plan(args)
    out = Path('saida') / name
    out.mkdir(parents=True, exist_ok=True)
    font = 'assets/Anton-Regular.ttf'
    if not Path(font).exists():
        font = '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'
    bg = Path('assets/fundo.jpg')
    with Image.open(bg) as img:
        if img.size != (1080, 1920):
            raise ValueError('O fundo precisa medir 1080 × 1920.')
    # Valida todas as perguntas selecionadas antes de renderizar/enviar qualquer vídeo.
    for scene in scenes:
        panel(scene['pergunta'], work / f"{scene['cena']}_pergunta.png", font)
    for scene in scenes:
        question_img = work / f"{scene['cena']}_pergunta.png"
        length = round(scene['fim']-scene['inicio'], 3)
        start_question = round(length-7, 3)
        final = out / f"{scene['cena']}_final.mp4"
        filters = ('[0:v]setsar=1[b];[1:v]crop=1080:960:(iw-1080)/2:0,setsar=1,setpts=PTS-STARTPTS[v];'
                   '[b][v]overlay=(W-w)/2:(H-h)/2[base];'
                   f"[base][2:v]overlay=(W-w)/2:1400:enable='gte(t,{start_question})'[out]")
        run('ffmpeg', '-y', '-v', 'error', '-loop', '1', '-framerate', '30', '-i', bg,
            '-ss', f"{scene['inicio']:.3f}", '-t', f'{length:.3f}', '-i', work/'convertido_4x3.mp4',
            '-loop', '1', '-i', question_img, '-filter_complex_threads', '1', '-filter_complex', filters,
            '-map', '[out]', '-map', '1:a:0', '-t', f'{length:.3f}', '-r', '30', '-c:v', 'libx264',
            '-preset', 'ultrafast', '-crf', '23', '-threads', '4', '-c:a', 'aac', '-movflags', '+faststart', final)
        # O instante da capa não insere nenhum quadro extra no MP4.
        title = json.dumps(scene['titulo'].strip(), ensure_ascii=False)
        final.with_suffix('.txt').write_text(
            f"titulo={title}\n\nCAPA_SEGUNDOS={int(scene['capa_segundos'])}\n\n"
            f"{scene['legenda'].strip()}\n\n{' '.join(scene['hashtags'])}\n", encoding='utf-8')
        print(f"Finalizada {scene['cena']} | {length:.3f}s | capa={scene['capa_segundos']:.3f}s", flush=True)
        if args.enviar_drive:
            upload_scene(final, name)
    write_json(out/'resumo.json', dict(manifest, cenas=[s['cena'] for s in scenes]))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('etapa', choices=['preparar', 'validar', 'finalizar'])
    parser.add_argument('--capitulo', required=True)
    parser.add_argument('--link', default='')
    parser.add_argument('--execucao', default='')
    parser.add_argument('--cenas', default='todas')
    parser.add_argument('--enviar-drive', action='store_true')
    args = parser.parse_args()
    if args.etapa == 'preparar':
        prepare(args)
    elif args.etapa == 'validar':
        _, _, _, scenes = load_plan(args)
        print(f'Plano válido. Cenas selecionadas: {len(scenes)}.')
    else:
        finish(args)


if __name__ == '__main__':
    main()
