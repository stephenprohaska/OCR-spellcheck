#!/usr/bin/env bash
# Install every tool the PDF spellcheck pipeline needs.
#
#   System (poppler-utils, tesseract, codespell, ocrmypdf):
#     - macOS  -> Homebrew
#     - Debian/Ubuntu -> apt
#   Python (pyspellchecker, ocrmypdf):
#     - pip (a virtualenv is recommended)
#
# Usage:  ./install_tools.sh
set -euo pipefail

SUDO=""
[ "$(id -u)" -ne 0 ] && SUDO="sudo"

OS="$(uname -s)"

install_system() {
  case "$OS" in
    Darwin)
      echo "==> Homebrew system packages"
      brew install poppler tesseract ocrmypdf codespell
      ;;
    Linux)
      echo "==> apt system packages"
      $SUDO apt-get update
      $SUDO apt-get install -y \
        poppler-utils \
        tesseract-ocr \
        ocrmypdf \
        codespell
      ;;
    *)
      echo "WARNING: unknown OS '$OS' — install manually:" >&2
      echo "  poppler-utils (pdftotext/pdfinfo/pdftoppm), tesseract, ocrmypdf, codespell" >&2
      return 1
      ;;
  esac
}

install_python() {
  echo "==> Python packages"
  # Prefer a virtualenv if one is active; otherwise install to the user site.
  if [ -n "${VIRTUAL_ENV:-}" ]; then
    python3 -m pip install --upgrade pip
    python3 -m pip install -r "$(cd "$(dirname "$0")" && pwd)/requirements.txt"
  else
    python3 -m pip install --user --upgrade pip
    python3 -m pip install --user -r "$(cd "$(dirname "$0")" && pwd)/requirements.txt"
  fi
}

install_system
install_python

echo "==> Verify"
for t in pdftotext pdfinfo pdftoppm tesseract ocrmypdf codespell; do
  printf '  %-12s %s\n' "$t" "$(command -v "$t" || echo MISSING)"
done
python3 -c "import spellchecker; print('  pyspellchecker', spellchecker.__version__)" 2>/dev/null \
  || echo "  pyspellchecker MISSING"
python3 -c "import ocrmypdf; print('  ocrmypdf', ocrmypdf.__version__)" 2>/dev/null \
  || echo "  ocrmypdf (python) MISSING"
