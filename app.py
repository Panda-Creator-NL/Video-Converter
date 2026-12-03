from collections import deque
from datetime import datetime
import glob
import os
import re
import subprocess
import threading

from flask import Flask, jsonify, render_template, request
import requests

app = Flask(__name__, static_folder='static', template_folder='templates')

BASE_DIR = '/videos'
VIDEO_EXTS = (
    '.mkv', '.mp4', '.avi', '.mov', '.wmv', '.flv', '.webm',
    '.ts', '.m4v', '.mpg', '.mpeg', '.vob', '.3gp'
)
ALLOWED_TARGETS = {'.mp4', '.mkv', '.avi', '.mov', '.webm', '.mp3'}
TEMP_PREFIX = '.tmp_conv_'

state_lock = threading.Lock()
current_process = None
is_running = False
stop_flag = False
status_msg = "💤 Klaar om te starten..."
progress_percent = 0
logs = []


def natural_sort_key(s):
    return [int(text) if text.isdigit() else text.lower() for text in re.split(r'(\d+)', s)]


def add_log(message):
    timestamp = datetime.now().strftime('%d-%m-%Y %H:%M:%S')
    with state_lock:
        logs.append(f"[{timestamp}] {message}")
        if len(logs) > 300:
            logs.pop(0)


def set_status(message, percent=None):
    global status_msg, progress_percent
    with state_lock:
        status_msg = message
        if percent is not None:
            progress_percent = max(0, min(100, int(percent)))


def is_stop_requested():
    with state_lock:
        return stop_flag


def safe_join_base(subpath):
    base_real = os.path.realpath(BASE_DIR)
    cleaned = (subpath or '').strip().lstrip('/')
    candidate = os.path.realpath(os.path.join(base_real, cleaned))
    if candidate != base_real and not candidate.startswith(base_real + os.sep):
        return None, ''
    rel = '' if candidate == base_real else os.path.relpath(candidate, base_real)
    return candidate, rel.replace('\\', '/')


def apply_unraid_permissions(file_path):
    try:
        puid = int(os.environ.get('PUID', '99'))
        pgid = int(os.environ.get('PGID', '100'))
        os.chown(file_path, puid, pgid)
    except Exception:
        pass
    try:
        os.chmod(file_path, 0o664)
    except Exception:
        pass


def remove_if_exists(file_path):
    try:
        if file_path and os.path.exists(file_path):
            os.remove(file_path)
    except OSError:
        pass


def send_discord(message):
    webhook_url = os.environ.get('DISCORD_WEBHOOK', '').strip()
    if not webhook_url or not webhook_url.startswith(('http://', 'https://')):
        return
    try:
        requests.post(webhook_url, json={"content": message}, timeout=10)
    except Exception as e:
        add_log(f"⚠️ Discord webhook fout: {e}")


def get_duration(file_path):
    cmd = [
        'ffprobe', '-v', 'error',
        '-show_entries', 'format=duration',
        '-of', 'default=noprint_wrappers=1:nokey=1',
        file_path
    ]
    try:
        output = subprocess.check_output(cmd, stderr=subprocess.STDOUT, timeout=30)
        return float(output.decode('utf-8', errors='replace').strip())
    except Exception:
        return 0.0


def detect_hw_encoder():
    render_devices = sorted(glob.glob('/dev/dri/renderD*'))
    if not render_devices:
        return 'cpu', None

    render_dev = render_devices[0]

    # 1. Test Intel QuickSync (via VAAPI-bridge op Linux)
    qsv_test = [
        'ffmpeg', '-v', 'error', '-nostdin',
        '-init_hw_device', f'vaapi=va:{render_dev}',
        '-init_hw_device', 'qsv=qs@va',
        '-filter_hw_device', 'qs',
        '-f', 'lavfi', '-i', 'testsrc=duration=0.1:size=128x128:rate=1',
        '-vf', 'format=nv12,hwupload=extra_hw_frames=64',
        '-c:v', 'h264_qsv', '-f', 'null', '-'
    ]
    try:
        res = subprocess.run(qsv_test, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=10)
        if res.returncode == 0:
            return 'qsv', render_dev
    except Exception:
        pass

    # 2. Test VAAPI (werkt op zowel Intel als AMD GPU's)
    vaapi_test = [
        'ffmpeg', '-v', 'error', '-nostdin',
        '-vaapi_device', render_dev,
        '-f', 'lavfi', '-i', 'testsrc=duration=0.1:size=128x128:rate=1',
        '-vf', 'format=nv12,hwupload',
        '-c:v', 'h264_vaapi', '-f', 'null', '-'
    ]
    try:
        res = subprocess.run(vaapi_test, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=10)
        if res.returncode == 0:
            return 'vaapi', render_dev
    except Exception:
        pass

    return 'cpu', None


def build_ffmpeg_cmd(in_file, out_file, target_ext, encoder_mode, render_dev):
    even_scale = 'scale=trunc(iw/2)*2:trunc(ih/2)*2'

    if target_ext in ('.mp4', '.mkv', '.mov'):
        if encoder_mode == 'qsv' and render_dev:
            cmd = [
                'ffmpeg', '-y', '-nostdin',
                '-init_hw_device', f'vaapi=va:{render_dev}',
                '-init_hw_device', 'qsv=qs@va',
                '-filter_hw_device', 'qs',
                '-i', in_file,
                '-map', '0:v:0', '-map', '0:a?',
                '-vf', f'{even_scale},format=nv12,hwupload=extra_hw_frames=64',
                '-c:v', 'h264_qsv', '-preset', 'faster', '-global_quality', '23',
                '-c:a', 'aac', '-b:a', '192k'
            ]
        elif encoder_mode == 'vaapi' and render_dev:
            cmd = [
                'ffmpeg', '-y', '-nostdin',
                '-vaapi_device', render_dev,
                '-i', in_file,
                '-map', '0:v:0', '-map', '0:a?',
                '-vf', f'{even_scale},format=nv12,hwupload',
                '-c:v', 'h264_vaapi', '-qp', '23',
                '-c:a', 'aac', '-b:a', '192k'
            ]
        else:
            cmd = [
                'ffmpeg', '-y', '-nostdin',
                '-i', in_file,
                '-map', '0:v:0', '-map', '0:a?',
                '-vf', even_scale,
                '-pix_fmt', 'yuv420p',
                '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '23',
                '-c:a', 'aac', '-b:a', '192k'
            ]
        if target_ext in ('.mp4', '.mov'):
            cmd.extend(['-movflags', '+faststart'])
        cmd.append(out_file)
        return cmd

    if target_ext == '.mp3':
        return [
            'ffmpeg', '-y', '-nostdin',
            '-i', in_file,
            '-vn', '-c:a', 'libmp3lame', '-q:a', '2',
            out_file
        ]

    if target_ext == '.webm':
        return [
            'ffmpeg', '-y', '-nostdin',
            '-i', in_file,
            '-map', '0:v:0', '-map', '0:a?',
            '-vf', even_scale,
            '-c:v', 'libvpx-vp9', '-crf', '32', '-b:v', '0',
            '-deadline', 'realtime', '-cpu-used', '4',
            '-c:a', 'libopus',
            out_file
        ]

    if target_ext == '.avi':
        return [
            'ffmpeg', '-y', '-nostdin',
            '-i', in_file,
            '-map', '0:v:0', '-map', '0:a?',
            '-vf', even_scale,
            '-c:v', 'mpeg4', '-q:v', '5',
            '-c:a', 'libmp3lame', '-q:a', '2',
            out_file
        ]

    return ['ffmpeg', '-y', '-nostdin', '-i', in_file, out_file]


def run_ffmpeg(cmd, file_name, duration):
    global current_process
    stderr_tail = deque(maxlen=8)
    last_log_percent = 0

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        encoding='utf-8',
        errors='replace'
    )
    with state_lock:
        current_process = proc

    try:
        if proc.stderr:
            for line in proc.stderr:
                if is_stop_requested():
                    break
                stripped = line.strip()
                if stripped and not stripped.startswith('frame='):
                    stderr_tail.append(stripped)

                match = re.search(r"time=(\d+):(\d{2}):(\d{2}\.\d+)", line)
                if match and duration > 0:
                    h, m, s = match.groups()
                    current_time = int(h) * 3600 + int(m) * 60 + float(s)
                    percent = min(99, int((current_time / duration) * 100))
                    set_status(f"🔄 Bezig met {file_name} ({percent}%) ⏳", percent)
                    if percent >= last_log_percent + 25:
                        add_log(f"⏳ Voortgang {file_name}: {percent}% voltooid...")
                        last_log_percent = percent

        if is_stop_requested():
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            except Exception:
                pass
            return -1, "Afgebroken door gebruiker"

        returncode = proc.wait()
        err_summary = stderr_tail[-1] if stderr_tail else f"FFmpeg exit code {returncode}"
        return returncode, err_summary
    finally:
        if proc.stderr:
            try:
                proc.stderr.close()
            except Exception:
                pass
        with state_lock:
            if current_process is proc:
                current_process = None


def convert_videos(subfolder, target_ext, delete_source=False):
    global is_running
    converted_count = 0
    failed_count = 0
    skipped_count = 0
    deleted_count = 0

    try:
        search_path, _ = safe_join_base(subfolder)
        if not search_path or not os.path.isdir(search_path):
            msg = f"🤷 Map niet gevonden: {subfolder or '/'}"
            set_status(msg, 0)
            add_log(msg)
            return

        loc_label = f"/{subfolder}" if subfolder else "/"
        del_label = " | Origineel verwijderen: AAN" if delete_source else ""
        add_log(f"🚀 Nieuwe taak gestart: converteren naar {target_ext.upper()} in {loc_label}{del_label}")
        set_status("🔍 Scannen van mappen...", 0)

        files_to_convert = []
        for root, dirs, files in os.walk(search_path):
            if is_stop_requested():
                set_status("🛑 Gestopt tijdens scannen.", 0)
                add_log("🛑 Proces afgebroken tijdens het scannen.")
                return

            dirs[:] = [d for d in dirs if d.lower() != 'featurettes' and not d.startswith('.')]
            for file in files:
                if file.startswith(TEMP_PREFIX) or file.startswith('.'):
                    continue
                lower_name = file.lower()
                if lower_name.endswith(VIDEO_EXTS) and not lower_name.endswith(target_ext):
                    in_file = os.path.join(root, file)
                    out_file = os.path.splitext(in_file)[0] + target_ext
                    if not os.path.exists(out_file):
                        files_to_convert.append((root, file))

        if not files_to_convert:
            add_log("🤷 Geen (nieuwe) video's gevonden om te converteren.")
            set_status("🤷 Geen nieuwe bestanden gevonden.", 0)
            return

        files_to_convert.sort(key=lambda x: (natural_sort_key(x[0]), natural_sort_key(x[1])))
        add_log(f"📋 {len(files_to_convert)} videobestand(en) gevonden. Hardware controleren...")

        encoder_mode, render_dev = detect_hw_encoder()
        if encoder_mode == 'qsv':
            add_log(f"⚡ Hardware Acceleratie (Intel QuickSync via {render_dev}) actief!")
        elif encoder_mode == 'vaapi':
            add_log(f"⚡ Hardware Acceleratie (VAAPI via {render_dev}) actief!")
        else:
            if os.path.exists('/dev/dri'):
                add_log("⚠️ /dev/dri gevonden, maar GPU-encoding kon niet worden gestart. Teruggevallen op CPU (libx264 veryfast).")
            else:
                add_log("🐢 Geen GPU gekoppeld. Software encoding (CPU, libx264 veryfast) is actief.")

        for idx, (root, file) in enumerate(files_to_convert, start=1):
            if is_stop_requested():
                set_status("🛑 Gestopt door gebruiker.", 0)
                add_log("🛑 Proces afgebroken.")
                return

            in_file = os.path.join(root, file)
            stem, _ = os.path.splitext(file)
            out_file = os.path.join(root, stem + target_ext)
            tmp_file = os.path.join(root, f"{TEMP_PREFIX}{stem}{target_ext}")

            if os.path.exists(out_file):
                skipped_count += 1
                add_log(f"⏭️ Overgeslagen: '{os.path.basename(out_file)}' bestaat al.")
                continue

            remove_if_exists(tmp_file)

            duration = get_duration(in_file)
            display_root = os.path.relpath(root, BASE_DIR)
            display_root = '/' if display_root == '.' else '/' + display_root.replace('\\', '/')
            add_log(f"📂 [{idx}/{len(files_to_convert)}] Map: {display_root} | 🎬 Start: {file}")
            set_status(f"🎬 [{idx}/{len(files_to_convert)}] Starten met {file} (0%)", 0)

            try:
                cmd = build_ffmpeg_cmd(in_file, tmp_file, target_ext, encoder_mode, render_dev)
                returncode, err_summary = run_ffmpeg(cmd, file, duration)

                if is_stop_requested():
                    remove_if_exists(tmp_file)
                    set_status("🛑 Gestopt. Halffabrikaat verwijderd.", 0)
                    add_log(f"🛑 Gestopt tijdens '{file}'. Tijdelijk bestand verwijderd.")
                    return

                # Automatische terugval naar CPU als hardware-encoding op dit specifieke bestand faalt
                if returncode != 0 and encoder_mode in ('qsv', 'vaapi') and target_ext in ('.mp4', '.mkv', '.mov'):
                    remove_if_exists(tmp_file)
                    add_log(f"⚠️ GPU-encoding mislukt voor '{file}' ({err_summary}). Opnieuw proberen via CPU...")
                    set_status(f"🔄 CPU-terugval voor {file} (0%)", 0)
                    cpu_cmd = build_ffmpeg_cmd(in_file, tmp_file, target_ext, 'cpu', None)
                    returncode, err_summary = run_ffmpeg(cpu_cmd, file, duration)

                    if is_stop_requested():
                        remove_if_exists(tmp_file)
                        set_status("🛑 Gestopt. Halffabrikaat verwijderd.", 0)
                        add_log(f"🛑 Gestopt tijdens '{file}'. Tijdelijk bestand verwijderd.")
                        return

                if returncode == 0 and os.path.exists(tmp_file) and os.path.getsize(tmp_file) > 0:
                    os.replace(tmp_file, out_file)
                    apply_unraid_permissions(out_file)
                    converted_count += 1
                    add_log(f"✅ Succes! '{file}' -> '{os.path.basename(out_file)}'")

                    if delete_source and os.path.exists(out_file) and os.path.getsize(out_file) > 0:
                        try:
                            os.remove(in_file)
                            deleted_count += 1
                            add_log(f"🗑️ Origineel verwijderd: '{file}'")
                        except OSError as del_err:
                            add_log(f"⚠️ Kon origineel '{file}' niet verwijderen: {del_err}")
                else:
                    remove_if_exists(tmp_file)
                    failed_count += 1
                    add_log(f"❌ Mislukt bij '{file}': {err_summary}")
            except Exception as e:
                remove_if_exists(tmp_file)
                failed_count += 1
                add_log(f"❌ Onverwachte fout bij '{file}': {e}")

        if not is_stop_requested():
            del_summary = f", {deleted_count} origineel verwijderd" if delete_source else ""
            if failed_count == 0:
                add_log(f"🎉 Klaar! {converted_count} bestand(en) succesvol omgezet ({skipped_count} overgeslagen{del_summary}).")
                set_status(f"✅ Klaar! ({converted_count} geconverteerd) ✨", 100)
                send_discord(f"🎉 **Wachtrij Voltooid!**\n{converted_count} bestand(en) succesvol geconverteerd naar `{target_ext.upper()}`{del_summary}! ✨")
            else:
                add_log(f"⚠️ Wachtrij afgerond met fouten: {converted_count} gelukt, {failed_count} mislukt, {skipped_count} overgeslagen{del_summary}.")
                set_status(f"⚠️ Klaar met {failed_count} fout(en) ({converted_count} gelukt)", 100)
                send_discord(f"⚠️ **Wachtrij Afgerond met Fouten**\nGelukt: {converted_count} | Mislukt: {failed_count} | Overgeslagen: {skipped_count}{del_summary}")
    finally:
        with state_lock:
            is_running = False
            current_process = None


@app.route('/')
def index():
    return render_template('index.html')


@app.route('/api/folders')
def get_folders():
    subpath = request.args.get('path', '')
    full_path, clean_rel = safe_join_base(subpath)
    if not full_path:
        full_path, clean_rel = os.path.realpath(BASE_DIR), ''

    folders = []
    if os.path.isdir(full_path):
        try:
            for entry in os.scandir(full_path):
                if entry.is_dir() and entry.name.lower() != 'featurettes' and not entry.name.startswith('.'):
                    folders.append(entry.name)
        except OSError:
            pass
    folders.sort(key=natural_sort_key)
    return jsonify({"current_path": clean_rel, "folders": folders})


@app.route('/api/logs')
def get_logs():
    with state_lock:
        return jsonify(list(logs))


@app.route('/api/status')
def api_status():
    with state_lock:
        return jsonify({
            "status": status_msg,
            "percent": progress_percent,
            "running": is_running
        })


@app.route('/status')
def status():
    with state_lock:
        return status_msg


@app.route('/start', methods=['POST'])
def start():
    global is_running, stop_flag

    folder_raw = request.form.get('folder', '')
    full_path, clean_rel = safe_join_base(folder_raw)
    if not full_path or not os.path.isdir(full_path):
        return jsonify({"ok": False, "message": "Ongeldige map geselecteerd."}), 400

    target_raw = request.form.get('target', 'mp4').strip().lower()
    target_ext = target_raw if target_raw.startswith('.') else f".{target_raw}"
    if target_ext not in ALLOWED_TARGETS:
        return jsonify({"ok": False, "message": "Niet-ondersteund doelformaat."}), 400

    delete_source = request.form.get('delete_source', '0').strip().lower() in ('1', 'true', 'yes', 'on')

    with state_lock:
        if is_running:
            return jsonify({"ok": False, "message": "Er is al een conversie bezig."}), 409
        is_running = True
        stop_flag = False

    worker = threading.Thread(target=convert_videos, args=(clean_rel, target_ext, delete_source), daemon=True)
    worker.start()
    return jsonify({"ok": True, "message": "Gestart"})


@app.route('/stop', methods=['POST'])
def stop():
    global stop_flag
    proc_to_stop = None
    with state_lock:
        if not is_running:
            return jsonify({"ok": False, "message": "Er draait momenteel geen conversie."})
        stop_flag = True
        proc_to_stop = current_process

    add_log("🛑 Annuleringsverzoek verstuurd...")
    set_status("⚠️ Conversie afbreken...")

    if proc_to_stop is not None:
        try:
            proc_to_stop.terminate()
        except Exception:
            pass

    return jsonify({"ok": True, "message": "Stopverzoek verstuurd"})


add_log("🟢 Container opgestart.")

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000)