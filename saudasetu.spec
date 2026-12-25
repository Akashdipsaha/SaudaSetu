# -*- mode: python ; coding: utf-8 -*-
# PC4_Sauda: one-dir bundle. The Flask service runs IN-PROCESS inside the
# launcher (frozen-safe), so service/mapper/etc are imported modules, not
# data files. whatsapp_bot\ and data\ ship BESIDE the exe (editable).
a = Analysis(
    ['master_launcher.py'],
    pathex=[],
    binaries=[],
    datas=[('assets/stil_logo.png', 'assets')],
    hiddenimports=['flask', 'requests', 'rapidfuzz', 'dotenv',
                   'reportlab', 'cv2', 'numpy', 'PIL', 'openpyxl',
                   'service', 'mapper', 'config',
                   'sauda_push', 'sauda_store', 'sauda_parser', 'contacts', 'make_contacts_template', 'scheduler', 'openpyxl', 'slip_gen', 'PIL', 'PIL.Image', 'PIL.ImageDraw', 'PIL.ImageFont', 'pymssql', 'sap_selftest', 'report_gen', 'preprocessor', 'broker_reports', 'pending_report', 'arrival_report', 'mr_report', 'pending_mr_report', 'sap_http', 'state_mirror', 'sap_flag_sync', 'ssl', 'neon_standby', 'pg8000', 'pg8000.dbapi', 'pg8000.native', 'pg8000.core', 'scramp', 'asn1crypto', 'dateutil'],
    hookspath=[], hooksconfig={}, runtime_hooks=[],
    # PERMANENT bloat guard: none of these are used by PC4, but PyInstaller
    # would happily bundle them from global site-packages via optional
    # imports (this is what pulled in torch and made the exe gigantic).
    excludes=['torch', 'torchvision', 'torchaudio', 'tensorflow', 'keras',
              'pandas', 'scipy', 'matplotlib', 'sklearn', 'transformers',
              'tokenizers', 'litellm', 'google.generativeai', 'IPython',
              'jupyter', 'notebook', 'sympy', 'numba', 'websockets',
              'gradio', 'uvicorn', 'fastapi'],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='SaudaSetu',
          console=False,   # windowed app (PC1 model); bot has its own console for the QR
          icon='saudasetu.ico')
coll = COLLECT(exe, a.binaries, a.datas, name='SaudaSetu')
