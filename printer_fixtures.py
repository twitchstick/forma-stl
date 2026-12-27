"""Sample printer reports and a test camera picture.

Used by the unit tests, and by the development preview when FORMA_FAKE_PRINTERS=1
is set (never on by default). The reports follow the shape Bambu Lab printers
send on device/<serial>/report; values are made up.
"""

import io
import time

# A P1S sends one full report after pushall, then small deltas with only what changed.
P1S_FULL = {
    'print': {
        'command': 'push_status',
        'sequence_id': '2001',
        'gcode_state': 'RUNNING',
        'stg_cur': 0,
        'mc_percent': 41,
        'mc_remaining_time': 87,
        'layer_num': 120,
        'total_layer_num': 300,
        'subtask_name': 'Benchy <fast>',
        'gcode_file': '/data/Metadata/plate_1.gcode',
        'nozzle_temper': 219.6,
        'nozzle_target_temper': 220,
        'bed_temper': 59.8,
        'bed_target_temper': 60,
        'chamber_temper': 31,
        'cooling_fan_speed': '15',
        'big_fan1_speed': '10',
        'big_fan2_speed': '0',
        'heatbreak_fan_speed': '15',
        'spd_lvl': 2,
        'spd_mag': 100,
        'wifi_signal': '-48dBm',
        'nozzle_diameter': '0.4',
        'nozzle_type': 'stainless_steel',
        'lights_report': [{'node': 'chamber_light', 'mode': 'on'}],
        'print_error': 0,
        'hms': [],
        'ams': {
            'ams': [
                {
                    'id': '0',
                    'humidity': '4',
                    'temp': '26.1',
                    'tray': [
                        {
                            'id': '0',
                            'tray_type': 'PLA',
                            'tray_sub_brands': 'PLA Basic',
                            'tray_color': 'F2F2F2FF',
                            'remain': 80,
                        },
                        {
                            'id': '1',
                            'tray_type': 'PLA',
                            'tray_sub_brands': 'PLA Matte',
                            'tray_color': '161616FF',
                            'remain': 35,
                        },
                        {
                            'id': '2',
                            'tray_type': 'PETG',
                            'tray_sub_brands': 'PETG HF',
                            'tray_color': 'D9583BFF',
                            'remain': -1,
                        },
                        {'id': '3'},
                    ],
                }
            ],
            'tray_now': '1',
            'ams_exist_bits': '1',
        },
        'vt_tray': {'id': '254', 'tray_type': 'TPU', 'tray_color': '3D86C9FF', 'remain': 0},
        'ipcam': {'ipcam_dvr': 'off'},
    }
}
P1S_DELTAS = [
    {'print': {'command': 'push_status', 'sequence_id': '2002', 'nozzle_temper': 220.1, 'mc_percent': 42}},
    {'print': {'command': 'push_status', 'sequence_id': '2003', 'layer_num': 126, 'mc_remaining_time': 84}},
    {
        'print': {
            'command': 'push_status',
            'sequence_id': '2004',
            'gcode_state': 'PAUSE',
            'stg_cur': 6,
            'print_error': 0x07008011,
            'hms': [{'attr': 0x07000300, 'code': 0x00020001}],
        }
    },
]


# H2D (and newer H2S firmware) report extruders, bed and chamber under "device",
# with temperatures packed as current (low 16 bits) and target (high 16 bits).
def packed(current, target):
    return (int(target) << 16) | int(current)


H2D_REPORT = {
    'print': {
        'command': 'push_status',
        'sequence_id': '501',
        'gcode_state': 'RUNNING',
        'stg_cur': 0,
        'mc_percent': 68,
        'mc_remaining_time': 152,
        'layer_num': 410,
        'total_layer_num': 602,
        'subtask_name': 'Two-colour gear set',
        'gcode_file': 'gears.gcode.3mf',
        'cooling_fan_speed': '12',
        'big_fan1_speed': '8',
        'big_fan2_speed': '5',
        'heatbreak_fan_speed': '15',
        'spd_lvl': 3,
        'spd_mag': 124,
        'wifi_signal': '-61dBm',
        'lights_report': [{'node': 'chamber_light', 'mode': 'on'}, {'node': 'work_light', 'mode': 'off'}],
        'print_error': 0,
        'hms': [{'attr': 0x0C000300, 'code': 0x00030008}],
        'device': {
            'extruder': {
                'state': 0x12,
                'info': [
                    {'id': 0, 'temp': packed(250, 250), 'snow': 0x0001},
                    {'id': 1, 'temp': packed(158, 220), 'snow': 0x0102},
                ],
            },
            'bed': {'info': {'temp': packed(85, 90)}},
            'ctc': {'info': {'temp': packed(38, 0)}},
            'nozzle': {
                'info': [
                    {'id': 0, 'diameter': 0.4, 'type': 'HS01'},
                    {'id': 1, 'diameter': 0.6, 'type': 'HH01'},
                ]
            },
        },
        'ams': {
            'ams': [
                {
                    'id': '0',
                    'humidity': '5',
                    'humidity_raw': '18',
                    'temp': '27.4',
                    'tray': [
                        {'id': '0', 'tray_type': 'PLA', 'tray_color': 'E09A2CFF', 'remain': 90},
                        {'id': '1', 'tray_type': 'PLA', 'tray_color': '2F9E94FF', 'remain': 55},
                        {'id': '2', 'tray_type': 'ABS', 'tray_color': '000000FF', 'remain': 12},
                        {'id': '3', 'tray_type': 'PLA-CF', 'tray_color': '8A7D70FF', 'remain': 70},
                    ],
                },
                {
                    'id': '1',
                    'humidity': '3',
                    'humidity_raw': '41',
                    'temp': '25.0',
                    'tray': [
                        {'id': '0', 'tray_type': 'PETG', 'tray_color': '6A6FD1FF', 'remain': 100},
                        {'id': '1'},
                        {'id': '2', 'tray_type': 'PETG', 'tray_color': 'CF5A94FF', 'remain': 64},
                        {'id': '3'},
                    ],
                },
            ],
            'tray_now': '255',
        },
        'vt_tray': {'id': '254', 'tray_type': '', 'tray_color': '00000000', 'remain': 0},
        'ipcam': {'rtsp_url': 'rtsps://192.0.2.10/streaming/live/1'},
    }
}

H2S_REPORT = {
    'print': {
        'command': 'push_status',
        'gcode_state': 'IDLE',
        'stg_cur': -1,
        'mc_percent': 0,
        'mc_remaining_time': 0,
        'subtask_name': '',
        'cooling_fan_speed': '0',
        'big_fan1_speed': '0',
        'big_fan2_speed': '0',
        'heatbreak_fan_speed': '0',
        'spd_lvl': 1,
        'wifi_signal': '-55dBm',
        'lights_report': [{'node': 'chamber_light', 'mode': 'off'}],
        'print_error': 0,
        'hms': [],
        'device': {
            'extruder': {'state': 0x01, 'info': [{'id': 0, 'temp': packed(27, 0)}]},
            'bed': {'info': {'temp': packed(25, 0)}},
            'ctc': {'info': {'temp': packed(24, 0)}},
            'nozzle': {'info': [{'id': 0, 'diameter': 0.4, 'type': 'HS01'}]},
        },
        'ams': {
            'ams': [
                {
                    'id': '0',
                    'humidity': '2',
                    'humidity_raw': '52',
                    'temp': '23.5',
                    'tray': [
                        {'id': '0', 'tray_type': 'PLA', 'tray_color': 'FFFFFFFF', 'remain': 100},
                        {'id': '1', 'tray_type': 'PLA', 'tray_color': '4F9D5DFF', 'remain': 20},
                        {'id': '2'},
                        {'id': '3'},
                    ],
                }
            ],
            'tray_now': '255',
        },
    }
}


# A Snapmaker U1 part-way through a three-colour print, as its Moonraker service reports it.
U1_STATUS = {
    'webhooks': {'state': 'ready', 'state_message': 'Printer is ready'},
    'print_stats': {
        'state': 'printing',
        'filename': 'Lamp shade.gcode',
        'print_duration': 4210.5,
        'total_duration': 4688.1,
        'exception': {},
        'message': '',
        'info': {'total_layer': 240, 'current_layer': 88},
    },
    'virtual_sdcard': {'progress': 0.3712},
    'toolhead': {'extruder': 'extruder2'},
    'heater_bed': {'temperature': 59.94, 'target': 60.0},
    'extruder': {'temperature': 151.2, 'target': 150.0, 'nozzle_diameter': 0.4, 'nozzle_volume_type': 'standard'},
    'extruder1': {'temperature': 149.6, 'target': 150.0, 'nozzle_diameter': 0.4, 'nozzle_volume_type': 'standard'},
    'extruder2': {'temperature': 220.3, 'target': 220.0, 'nozzle_diameter': 0.4, 'nozzle_volume_type': 'high_flow'},
    'extruder3': {'temperature': 31.0, 'target': 0.0, 'nozzle_diameter': 0.6, 'nozzle_volume_type': 'standard'},
    'temperature_sensor cavity': {'temperature': 34.18},
    'fan': {'speed': 0.0},
    'fan_generic e1_fan': {'speed': 0.0},
    'fan_generic e2_fan': {'speed': 0.8},
    'fan_generic e3_fan': {'speed': 0.0},
    'fan_generic cavity_fan': {'speed': 0.35},
    'led cavity_led': {'color_data': [[0.0, 0.0, 0.0, 1.0]]},
    'gcode_move': {'speed_factor': 1.0},
    'machine_state_manager': {'main_state': 1, 'action_code': 0},
    'print_task_config': {
        'filament_vendor': ['Snapmaker', 'Snapmaker', 'Polymaker', 'NONE'],
        'filament_type': ['PLA', 'PLA', 'PLA', 'NONE'],
        'filament_sub_type': ['SnapSpeed', 'Matte', 'NONE', 'NONE'],
        'filament_color_rgba': ['F1EEE8FF', '2E6F62FF', 'E08A62FF', 'FFFFFFFF'],
        'filament_exist': [True, True, True, False],
        'extruders_used': [True, True, True, False],
    },
    'exception_manager': {
        'exceptions': [
            {'id': 523, 'index': 1, 'code': 37, 'level': 1, 'message': 'Toolhead maintenance is recommended'}
        ]
    },
}
U1_DETAILS = {'estimated_time': 11340, 'layer_count': 240}


def fixture_for(preset):
    """Reports a fake printer replays: one full report, then deltas."""
    if preset == 'h2d':
        return [H2D_REPORT]
    if preset == 'h2s':
        return [H2S_REPORT]
    return [P1S_FULL, *P1S_DELTAS[:2]]


def camera_frame(label='Forma test camera', width=1280, height=720):
    """A JPEG test picture with a label and the current time."""
    from PIL import Image, ImageDraw, ImageFont

    try:
        big, small = (
            ImageFont.load_default(size=max(12, height // 16)),
            ImageFont.load_default(size=max(10, height // 28)),
        )
    except TypeError:  # Pillow before 10.1
        big = small = ImageFont.load_default()
    image = Image.new('RGB', (width, height), (38, 36, 33))
    draw = ImageDraw.Draw(image)
    step = max(20, width // 16)
    for x in range(0, width, step):
        draw.line([(x, 0), (x, height)], fill=(52, 50, 46))
    for y in range(0, height, step):
        draw.line([(0, y), (width, y)], fill=(52, 50, 46))
    # A build plate with a part on it, so the picture reads as a printer camera.
    plate = (width * 0.2, height * 0.55, width * 0.8, height * 0.9)
    draw.polygon(
        [
            (plate[0] + width * 0.08, plate[1]),
            (plate[2] - width * 0.08, plate[1]),
            (plate[2], plate[3]),
            (plate[0], plate[3]),
        ],
        fill=(70, 68, 64),
    )
    draw.rectangle([width * 0.44, height * 0.48, width * 0.56, height * 0.72], fill=(224, 138, 98))
    draw.text((width * 0.04, height * 0.06), label, fill=(241, 238, 232), font=big)
    draw.text((width * 0.04, height * 0.9), time.strftime('%H:%M:%S'), fill=(168, 162, 151), font=small)
    out = io.BytesIO()
    image.save(out, 'JPEG', quality=70)
    return out.getvalue()
