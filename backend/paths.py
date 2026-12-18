"""Where the project's top folder is.

Files that each server keeps for itself (config.json, format_model.json,
web.config) and folders the app serves (frontend/dist, manuals,
announcement_media) live in the project top folder, not inside backend/.
Sample: PROJECT_ROOT -> 'E:\\PIIPS_Application'
"""

import os

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
