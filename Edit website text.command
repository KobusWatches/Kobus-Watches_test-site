#!/bin/bash
# Double-click to open the Kobus website text editor in your browser.
# Keep the Terminal window open while editing; close it when you're done.
cd "$(dirname "$0")" || exit 1
exec /usr/bin/python3 text-editor/server.py
