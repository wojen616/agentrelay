"""Moduł OpenAI Codex: osobny od Claude, można go wyłączyć bez wpływu na resztę aplikacji.

Rozmawia z zainstalowanym `codex` wyłącznie przez oficjalny App Server (JSON-RPC po stdio). Logowaniem i tokenami
zajmuje się sam Codex; aplikacja ich nie czyta.
"""
