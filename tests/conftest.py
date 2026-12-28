import os

# Testy sprawdzają polskie napisy, niezależnie od języka komputera. Musi być ustawione przed importem aplikacji.
os.environ.setdefault("CLAUDE_OVERLAY_LANG", "pl")
