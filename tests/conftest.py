import os

# Testy sprawdzają polskie napisy, niezależnie od języka komputera. Musi być ustawione przed importem aplikacji.
os.environ.setdefault("AGENTRELAY_LANG", "pl")
os.environ["AGENTRELAY_CODEX"] = "/brak"  # testy nigdy nie uruchamiają prawdziwego Codexa
