# master_runner.py
import json
import subprocess
import sys
import os
import time

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = SCRIPT_DIR
sys.path.append(os.path.join(PROJECT_ROOT, 'src'))

from zerobot.utils.exchange import Exchange
from zerobot.utils.strategy_list import add_orphaned_open_positions as _add_orphaned_open_positions
from zerobot.utils.papier_boerse import zwilling_aktiv
import check_brick_sync


def main():
    settings_file             = os.path.join(SCRIPT_DIR, 'settings.json')
    optimization_results_file = os.path.join(SCRIPT_DIR, 'artifacts', 'results', 'optimization_results.json')
    bot_runner_script         = os.path.join(SCRIPT_DIR, 'src', 'zerobot', 'strategy', 'run.py')
    secret_file               = os.path.join(SCRIPT_DIR, 'secret.json')
    python_executable         = os.path.join(SCRIPT_DIR, '.venv', 'bin', 'python3')

    if not os.path.exists(python_executable):
        print(f"Fehler: Python-Interpreter in der venv nicht gefunden unter {python_executable}")
        return

    print("=======================================================")
    print("ZeroBot Master Runner v1.0 (EAR)")
    print("=======================================================")

    auto_opt_script = os.path.join(SCRIPT_DIR, 'auto_optimizer_scheduler.py')
    if os.path.exists(auto_opt_script):
        print("[Auto-Optimizer] Prüfe ob Optimierung fällig...")
        logs_dir = os.path.join(SCRIPT_DIR, 'logs')
        os.makedirs(logs_dir, exist_ok=True)
        subprocess.Popen(
            [python_executable, auto_opt_script],
            stdout=open(os.path.join(logs_dir, 'auto_optimizer_trigger.log'), 'a'),
            stderr=subprocess.STDOUT,
        )

    try:
        with open(settings_file, 'r') as f:
            settings = json.load(f)

        with open(secret_file, 'r') as f:
            secrets = json.load(f)

        if not secrets.get('zerobot'):
            print("Fehler: Kein 'zerobot'-Account in secret.json gefunden.")
            return

        main_account_config = secrets['zerobot'][0]
        print(f"Account: {main_account_config.get('name', 'Standard')}")

        live_settings  = settings.get('live_trading_settings', {})
        use_autopilot  = live_settings.get('use_auto_optimizer_results', False)
        strategy_list  = []

        if use_autopilot:
            print("Modus: Autopilot. Lese Optimierungs-Ergebnisse...")
            if os.path.exists(optimization_results_file):
                with open(optimization_results_file, 'r') as f:
                    strategy_config = json.load(f)
                strategy_list = strategy_config.get('optimal_portfolio', [])
            else:
                print("Warnung: Keine Optimierungs-Ergebnisse gefunden.")
        else:
            print("Modus: Manuell. Lese Strategien aus settings.json...")
            strategy_list = live_settings.get('active_strategies', [])

        _record_team(strategy_list)  # ohne verwaiste Positionen: die gehoeren nicht zum Team
        team_list     = list(strategy_list)
        strategy_list = _add_orphaned_open_positions(list(strategy_list), SCRIPT_DIR)

        if not strategy_list:
            print("Keine aktiven Strategien gefunden.")
            return

        print("[Brick-Sync] Pruefe Live-Ketten gegen Referenz...")
        try:
            check_brick_sync.run(dry_run=False)
        except Exception as e:
            # Darf den eigentlichen Trading-Zyklus nie blockieren, egal was
            # hier schiefgeht -- Sync-Check ist eine Absicherung, keine
            # Voraussetzung fuer full_trade_cycle.
            print(f"[Brick-Sync] Fehler (Zyklus laeuft trotzdem weiter): {e}")

        daily_check = os.path.join(SCRIPT_DIR, 'daily_live_vs_backtest_check.py')
        if os.path.exists(daily_check):  # taeglicher Live-vs-Backtest-Abgleich (prueft selbst, ob faellig)
            os.makedirs(os.path.join(SCRIPT_DIR, 'logs'), exist_ok=True)
            with open(os.path.join(SCRIPT_DIR, 'logs', 'daily_live_vs_backtest_check.log'), 'a') as log_f:
                subprocess.Popen([python_executable, daily_check], stdout=log_f, stderr=subprocess.STDOUT)

        print("=======================================================")

        _starte_runden(strategy_list, python_executable, bot_runner_script, zwilling=False)

        # Papier-Zwilling ("echtgeld": {"aktiv": true, "zwilling": true}): dieselben Strategien im Papierkonto
        # artifacts/papier -- eigene Brick-Ketten (artifacts/db_zwilling), Logs *_zwilling.log, kein Telegram
        if zwilling_aktiv(settings):
            print("\n--- Papier-Zwilling ---")
            zw_list = _add_orphaned_open_positions(list(team_list), SCRIPT_DIR, db='db_zwilling')
            _starte_runden(zw_list, python_executable, bot_runner_script, zwilling=True)

    except FileNotFoundError as e:
        print(f"Fehler: Datei nicht gefunden: {e}")
    except Exception as e:
        print(f"Unerwarteter Fehler: {e}")


def _starte_runden(strategy_list, python_executable, bot_runner_script, zwilling=False):
        """Startet run.py je Strategie im Hintergrund (Echtgeld oder Papier-Zwilling per ZEROBOT_ZWILLING)."""
        env = dict(os.environ, ZEROBOT_ZWILLING='1' if zwilling else '0')
        for strategy_info in strategy_list:
            if isinstance(strategy_info, dict):
                if not strategy_info.get("active", True):
                    continue
                symbol    = strategy_info.get('symbol')
                timeframe = strategy_info.get('timeframe')

            elif isinstance(strategy_info, str):
                config_path = os.path.join(SCRIPT_DIR, 'src', 'zerobot', 'strategy', 'configs', strategy_info)
                if os.path.exists(config_path):
                    with open(config_path, 'r') as cf:
                        c_data    = json.load(cf)
                        symbol    = c_data['market']['symbol']
                        timeframe = c_data['market']['timeframe']
                else:
                    print(f"Warnung: Config fehlt: {config_path}")
                    continue
            else:
                continue

            if not symbol or not timeframe:
                continue

            print(f"\n--- Starte {'[ZWILLING] ' if zwilling else ''}Bot für: {symbol} ({timeframe}) ---")
            command = [python_executable, bot_runner_script,
                       "--symbol", symbol, "--timeframe", timeframe]
            subprocess.Popen(command, env=env)
            time.sleep(2)


def _record_team(strategy_list):
    """Teamhistorie: welches Portfolio ab wann live lief (fuer Live-vs-Backtest-Abgleich)."""
    try:
        sys.path.insert(0, os.path.join(SCRIPT_DIR, 'src'))
        from zerobot.utils.team_history import record_team, strategy_key
        keys = []
        for s in strategy_list:
            if isinstance(s, dict) and s.get('active', True) and s.get('symbol') and s.get('timeframe'):
                keys.append(strategy_key(s['symbol'], s['timeframe']))
            elif isinstance(s, str) and s.startswith('config_') and s.endswith('.json'):
                keys.append(s[len('config_'):-len('.json')])
        if record_team(keys, source='master_runner'):
            print(f"Teamhistorie: neues Team aufgezeichnet ({len(keys)} Strategien).")
    except Exception as e:
        print(f"Warnung: Teamhistorie nicht geschrieben: {e}")


if __name__ == "__main__":
    main()
