# RFID Canteen Kiosk Platform

Cashless canteen ordering with university RFID cards. Django + SQLite.

## Run it (Windows PowerShell / macOS / Linux)

```
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py seed_demo      # demo menu, 3 student accounts, admin / admin1234
python manage.py test           # 9 tests should pass
python manage.py runserver      # admin at http://127.0.0.1:8000/admin/
```

Demo cards: CARD0001 (PIN 1111), CARD0002 (2222), CARD0003 (3333), each with 1000 BDT.

## Build status

| Block | What | Status |
| --- | --- | --- |
| 0 | Setup, database, seed data | done |
| 1 | Ledger core and `pay()` | done, 9 tests pass |
| 2 | Kiosk flow (menu, cart, tap, PIN, receipt) | next |
| 3 | Kitchen screen | |
| 4 | Admin / university console | |
| 5 | Rent statement | |
| 6 | Peak simulation, test report, demo | |

## Rules the code enforces

- Balance is never stored; it is the sum of ledger entries.
- Ledger entries cannot be edited or deleted.
- `core/services.py` is the only place money moves.
- Paying twice with the same key charges once; paying a paid order with a new key is rejected.
