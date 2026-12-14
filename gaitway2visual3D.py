#kivy application to convert csv gaitway data to visual 3D ascii format
#import kivy app
from kivy.app import App
#import kivy  properties
from kivy.properties import ListProperty
from pathlib import Path
import math
import struct
import sys
import numpy as np
import pandas as pd

default_host_path = "Leave empty to use the same directory as the txt file else define your host path"
default_target_rate = "Auto from C3D (or enter target Hz, e.g. 2400)"

PARAMETERS = [
    'Time (s)', 'Speed (m/s)', 'Grade (%)',
    'GRFx lateral (N)', 'GRFy fore-aft (N)', 'GRFz vertical (N)',
    'CoPx lateral (m)', 'CoPy fore-aft (m)',
    'Mx (N.m)', 'My (N.m)', 'Mz (N.m)', 'Tz free moment (N.m)',
    'FxL(N)', 'FyL(N)', 'FzL(N)', 'CoPxL(m)', 'CoPyL(m)',
    'FxR(N)', 'FyR(N)', 'FzR(N)', 'CoPxR(m)', 'CoPyR(m)',
]


def _get_text_encoding():
    return 'mbcs' if sys.platform == 'win32' else 'cp1252'


def _decode_dec_float(raw_bytes):
    """Decode a 4-byte DEC PDP-11/VAX single-precision float to IEEE float."""
    if raw_bytes == b'\x00\x00\x00\x00':
        return 0.0
    # DEC float stores words in little-endian order with word-swapped layout and exponent bias +2 vs IEEE
    b = bytearray([raw_bytes[2], raw_bytes[3], raw_bytes[0], raw_bytes[1]])
    val = struct.unpack('<f', bytes(b))[0]
    return val / 4.0


def _unpack_c3d_float(raw_bytes, proc_type):
    if proc_type == 84:  # Intel PC IEEE little-endian
        return struct.unpack('<f', raw_bytes)[0]
    if proc_type == 86:  # MIPS/SGI IEEE big-endian
        return struct.unpack('>f', raw_bytes)[0]
    if proc_type == 85:  # DEC VAX
        return _decode_dec_float(raw_bytes)
    return struct.unpack('<f', raw_bytes)[0]


def read_c3d_analog_rate(c3d_path):
    """Read ANALOG:RATE (Hz) from a binary C3D file without external libraries.

    Returns float sampling rate in Hz, or None if the file is missing/empty/invalid
    or contains no analog rate information.
    """
    c3d_path = Path(c3d_path)
    if not c3d_path.exists() or c3d_path.stat().st_size < 512:
        return None

    with open(c3d_path, 'rb') as f:
        header = f.read(512)
        if len(header) < 512 or header[1] != 0x50:
            return None

        param_block = header[0]
        if param_block < 1:
            return None

        p_start = (param_block - 1) * 512
        f.seek(p_start)
        p_hdr = f.read(4)
        if len(p_hdr) < 4:
            return None

        num_blocks = p_hdr[2]
        proc_type = p_hdr[3]
        if num_blocks < 1:
            return None

        endian = '>' if proc_type == 86 else '<'
        analog_per_frame = struct.unpack(endian + 'H', header[18:20])[0]
        header_point_rate = _unpack_c3d_float(header[20:24], proc_type)

        param_bytes = p_hdr + f.read(num_blocks * 512 - 4)

    groups = {}
    analog_rate = None
    point_rate = None
    pos = 4
    limit = len(param_bytes)

    while pos + 2 <= limit:
        n_len = struct.unpack('b', param_bytes[pos:pos + 1])[0]
        gid = struct.unpack('b', param_bytes[pos + 1:pos + 2])[0]
        if n_len == 0:
            break
        name_len = abs(n_len)
        if pos + 2 + name_len + 2 > limit:
            break
        name = param_bytes[pos + 2:pos + 2 + name_len].decode('latin1', errors='replace').strip().upper()
        pos += 2 + name_len

        offset_next = struct.unpack(endian + 'H', param_bytes[pos:pos + 2])[0]
        next_pos = pos + offset_next if offset_next != 0 else limit

        if gid < 0:
            groups[-gid] = name
        else:
            gname = groups.get(gid, '')
            if gname in ('ANALOG', 'POINT') and name == 'RATE' and pos + 4 <= limit:
                dtype = struct.unpack('b', param_bytes[pos + 2:pos + 3])[0]
                ndim = param_bytes[pos + 3]
                dpos = pos + 4 + ndim
                if dtype == 4 and dpos + 4 <= limit:
                    rate_val = _unpack_c3d_float(param_bytes[dpos:dpos + 4], proc_type)
                    if gname == 'ANALOG':
                        analog_rate = rate_val
                    elif gname == 'POINT':
                        point_rate = rate_val

        if offset_next == 0:
            break
        pos = next_pos

    if analog_rate is not None and analog_rate > 0:
        return float(analog_rate)
    effective_point_rate = point_rate if (point_rate is not None and point_rate > 0) else header_point_rate
    if effective_point_rate and effective_point_rate > 0 and analog_per_frame > 0:
        return float(effective_point_rate * analog_per_frame)
    return None


def find_gaitway_header_and_rate(file_path, encoding=None):
    """Find the last header row index before numeric data and the Gaitway sample rate (Hz)."""
    encoding = encoding or _get_text_encoding()
    last_non_empty_idx = None
    source_rate = None

    with open(file_path, 'r', encoding=encoding, newline='\n') as f:
        for idx, raw_line in enumerate(f):
            line = raw_line.rstrip('\r\n')
            if not line.strip():
                continue
            parts = line.split('\t')
            if parts[0].strip() == 'Sample rate (Hz)' and len(parts) > 1:
                try:
                    source_rate = float(parts[1].strip())
                except ValueError:
                    pass
            if len(parts) >= 2:
                try:
                    t_val = float(parts[0])
                    v_val = float(parts[1])
                    if not (math.isnan(t_val) or math.isinf(t_val) or math.isnan(v_val) or math.isinf(v_val)):
                        if last_non_empty_idx is None:
                            raise ValueError(f"No header row found before numeric data in {file_path}")
                        return last_non_empty_idx, source_rate
                except ValueError:
                    pass
            last_non_empty_idx = idx

    raise ValueError(f"No numeric data found in {file_path}")


def interpolate_series_linear(time_orig, values, time_new):
    """Piecewise linear interpolation preserving NaN segments (e.g. CoP during swing)."""
    idx_hi = np.searchsorted(time_orig, time_new, side='right')
    idx_hi = np.clip(idx_hi, 1, len(time_orig) - 1)
    idx_lo = idx_hi - 1
    t_lo = time_orig[idx_lo]
    t_hi = time_orig[idx_hi]
    dt = t_hi - t_lo
    alpha = np.where(dt > 0.0, (time_new - t_lo) / dt, 0.0)
    y_lo = values[idx_lo]
    y_hi = values[idx_hi]
    return np.where(
        alpha <= 0.0,
        y_lo,
        np.where(alpha >= 1.0, y_hi, y_lo + alpha * (y_hi - y_lo)),
    )


def resample_gaitway_dataframe(datas, target_rate, source_rate=None):
    """Resample Gaitway signals linearly onto a uniform time grid at target_rate (Hz)."""
    time_orig = pd.to_numeric(datas['Time (s)'], errors='coerce').to_numpy(dtype=float)
    if len(time_orig) < 2:
        return datas.reset_index(drop=True)

    if source_rate is None or source_rate <= 0:
        median_dt = float(np.median(np.diff(time_orig)))
        source_rate = (1.0 / median_dt) if median_dt > 0 else None

    if target_rate is None or target_rate <= 0:
        return datas.reset_index(drop=True)
    if source_rate is not None and abs(target_rate - source_rate) < 1e-6:
        return datas.reset_index(drop=True)

    t0 = float(time_orig[0])
    t_end = float(time_orig[-1])
    n_samples = int(math.floor((t_end - t0) * target_rate + 1e-9)) + 1
    t_new = t0 + np.arange(n_samples, dtype=float) / target_rate
    t_new = np.minimum(t_new, t_end)

    resampled = {}
    for col in datas.columns:
        if col == 'Time (s)':
            resampled[col] = np.round(t_new, 9)
        else:
            vals = pd.to_numeric(datas[col], errors='coerce').to_numpy(dtype=float)
            resampled[col] = interpolate_series_linear(time_orig, vals, t_new)

    return pd.DataFrame(resampled)


#read txt file and convert to visual 3D format
def convert_txt_file(file_path, host_path, target_rate_override=None):
    file_path = Path(file_path)
    encoding = _get_text_encoding()

    #dynamically detect the header row before numeric values and Gaitway sample rate
    header_idx, source_rate = find_gaitway_header_and_rate(file_path, encoding=encoding)

    #open the txt file
    df = pd.read_table(file_path, sep='\t', header=header_idx, encoding=encoding)
    #extract GRFx lateral (N), GRFy fore-aft (N), GRFz vertical (N), CoPx lateral (m), CoPy fore-aft (m), Mx (N.m), My (N.m), Mz (N.m) as FP1
    datas = df[PARAMETERS]

    #determine target sampling rate (manual override > C3D ANALOG:RATE > Gaitway source rate)
    local_c3d = file_path.with_suffix('.c3d')
    if target_rate_override is not None:
        target_rate = float(target_rate_override)
        rate_source = 'manual'
    else:
        c3d_rate = read_c3d_analog_rate(local_c3d)
        if c3d_rate is not None:
            target_rate = c3d_rate
            rate_source = 'C3D'
        else:
            target_rate = source_rate
            rate_source = 'Gaitway'

    datas = resample_gaitway_dataframe(datas, target_rate, source_rate=source_rate)

    #c3d file path
    c3d_file = file_path.with_suffix('.c3d')
    #if host_path is empty use the same directory as the txt file
    #else use path defined by user
    if host_path == default_host_path or host_path == "":
        host_path = file_path.parent
    else:
        host_path = Path(host_path)
    c3d_file = host_path / c3d_file.name

    #write file header
    header = ""
    #first line is c3d file path for each daataframe in datas
    cols = len(datas.columns)
    for i in range(cols):
        header += '\t' + str(c3d_file)
    header += '\n'
    #second line is signal name
    params = []
    for parameter in PARAMETERS:
        #remove text after space
        params.append('Gaitway.' + parameter.split(' ')[0].split('(')[0])
    #join with tab parameter to header
    header += '\t'
    header += '\t'.join(params)
    header += '\n'
    #third line is signal type
    for i in range(cols):
        header += '\t' + 'ANALOG'
    header += '\n'
    #fourth line is signal folder
    for i in range(cols):
        header += '\t' + 'ORIGINAL'
    header += '\n'
    #fifth line is COMPONENT
    header += 'ITEM'
    for i in range(cols):
        header += '\tX'
    header += '\n'

    #export datas to string
    content = datas.to_csv(header=False, sep='\t', lineterminator='\n')

    #write to file
    #add _converted to filename
    with open(file_path.with_name(file_path.stem + '_converted.txt'), 'w', encoding=encoding, newline='\n') as f:
        f.write(header + content)

    return {
        'header_row': header_idx,
        'source_rate': source_rate,
        'target_rate': target_rate,
        'rate_source': rate_source,
        'samples': len(datas),
    }


class Gaitway2Visual3DApp(App):
    files_list = ListProperty([])

    def build(self):
        #set default host path and target rate
        self.root.ids.host_path.text = default_host_path
        self.root.ids.target_rate.text = default_target_rate

    #recusively search for the txt file in the subdirectories matching the c3d file
    def check_dir(self, path):
        c3d_files = list(path.glob('*.c3d'))
        #if there is a c3d file in the directory search for the txt file with the same name
        if c3d_files:
            for c3d_file in c3d_files:
                txt_file = c3d_file.with_suffix('.txt')
                if txt_file.exists():
                    self.files_list.append(path / txt_file)
                else:
                    #warning no matching txt file
                    pass
        #else search for the txt file in the subdirectories
        else:
            if path.is_dir():
                for x in path.iterdir():
                    if x.is_dir():
                        self.check_dir(x)

    #list all file paths in the directory
    def list_files(self, path):
        self.root.ids.text_input.text = "SEARCHING FOR FILES IN " + str(path) + '\n'
        self.files_list = []
        p = Path(path)
        #iteration through all the directories
        self.check_dir(p)
        self.root.ids.text_input.text += '\n'.join(["\t" + str(file) for file in self.files_list]) + '\n'

    #convert the txt file to visual 3D format
    def process_files(self):
        rate_text = self.root.ids.target_rate.text.strip()
        target_rate_override = None
        if rate_text and rate_text != default_target_rate:
            try:
                target_rate_override = float(rate_text)
                if target_rate_override <= 0:
                    raise ValueError("Target rate must be positive")
            except ValueError:
                self.root.ids.text_input.text += f"ERROR: Invalid target rate '{rate_text}'\n"
                return

        self.root.ids.text_input.text += "START FILES CONVERSION\n"
        for file in self.files_list:
            self.root.ids.text_input.text += "\tConverting " + str(file) + '\n'
            try:
                info = convert_txt_file(file, self.root.ids.host_path.text, target_rate_override=target_rate_override)
                self.root.ids.text_input.text += (
                    f"\t\tOK (header row {info['header_row']}, "
                    f"{info['source_rate']} Hz -> {info['target_rate']} Hz [{info['rate_source']}], "
                    f"{info['samples']} samples)\n"
                )
            except Exception as exc:
                self.root.ids.text_input.text += f"\t\tERROR: {exc}\n"
        self.root.ids.text_input.text += "END FILES CONVERSION\n"

if __name__ == '__main__':
    import os
    from kivy.resources import resource_add_path, resource_find
    #load resources from the PyInstaller bundle
    if hasattr(sys, '_MEIPASS'):
        resource_add_path(os.path.join(sys._MEIPASS))
    #run
    Gaitway2Visual3DApp().run()