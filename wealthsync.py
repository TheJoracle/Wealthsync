# -*- coding: utf-8 -*-
import sys
import io

# Force UTF-8 encoding and unbuffered output for stdout/stderr on Windows
if sys.platform == 'win32':
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace', line_buffering=True)
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace', line_buffering=True)

from http.server import HTTPServer, BaseHTTPRequestHandler
import json
import sqlite3
from urllib.parse import parse_qs, urlparse
from datetime import datetime, timedelta
import urllib.request
import time
import threading
import os
import base64
import hashlib

# Database path configuration
def get_db_path():
    """Get database path - use /data for Fly.io, local directory otherwise"""
    if os.path.exists('/data'):
        return '/data/portfolio.db'
    return 'portfolio.db'

# Session management
sessions = {}  # {session_id: user_id}

# Testing mode - set to True to bypass login (uses default user_id=2 for hidde)
TESTING_MODE = True
DEFAULT_TEST_USER_ID = 2

def generate_session_id():
    """Generate a secure random session ID"""
    return hashlib.sha256(os.urandom(32)).hexdigest()

def hash_password(password):
    """Hash a password using SHA-256"""
    return hashlib.sha256(password.encode('utf-8')).hexdigest()

def create_user(username, password, email=None):
    """Create a new user account"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    try:
        password_hash = hash_password(password)
        c.execute('INSERT INTO users (username, password_hash, email) VALUES (?, ?, ?)',
                 (username, password_hash, email))
        conn.commit()
        user_id = c.lastrowid
        conn.close()
        return {'success': True, 'user_id': user_id}
    except sqlite3.IntegrityError:
        conn.close()
        return {'success': False, 'error': 'Username already exists'}

def authenticate_user(username, password):
    """Authenticate a user and return user_id if successful"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    password_hash = hash_password(password)
    c.execute('SELECT id, username FROM users WHERE username = ? AND password_hash = ?',
             (username, password_hash))
    user = c.fetchone()

    if user:
        # Update last login
        c.execute('UPDATE users SET last_login = ? WHERE id = ?',
                 (datetime.now().isoformat(), user[0]))
        conn.commit()
        conn.close()
        return {'success': True, 'user_id': user[0], 'username': user[1]}

    conn.close()
    return {'success': False, 'error': 'Invalid username or password'}

def get_user_from_session(session_id):
    """Get user_id from session_id (checks database for persistence)"""
    # First check in-memory cache
    if session_id in sessions:
        return sessions[session_id]

    # If not in memory, check database
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    # Check if there's a sessions table and query it
    c.execute("""SELECT name FROM sqlite_master WHERE type='table' AND name='sessions'""")
    if c.fetchone():
        c.execute("""SELECT user_id FROM sessions
                     WHERE token = ? AND expires_at > datetime('now')""",
                  (session_id,))
        result = c.fetchone()
        conn.close()

        if result:
            user_id = result[0]
            # Cache in memory
            sessions[session_id] = user_id
            return user_id

    conn.close()
    return None

def save_session_to_db(session_id, user_id):
    """Save session to database for persistence across restarts"""
    from datetime import datetime, timedelta

    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    # Use existing sessions table schema (token column, not session_id)
    # Existing schema: id, user_id, token, expires_at, created_at, last_used

    # Calculate expiration (30 days from now)
    expires_at = (datetime.now() + timedelta(days=30)).isoformat()

    # Delete any existing session with this token first
    c.execute("""DELETE FROM sessions WHERE token = ?""", (session_id,))

    # Insert new session using existing schema
    c.execute("""INSERT INTO sessions (user_id, token, expires_at, created_at, last_used)
                 VALUES (?, ?, ?, datetime('now'), datetime('now'))""",
              (user_id, session_id, expires_at))

    conn.commit()
    conn.close()

# Initialize database
def init_db():
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    # Users table
    c.execute('''
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            email TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            last_login TEXT
        )
    ''')
    c.execute('CREATE INDEX IF NOT EXISTS idx_users_username ON users(username)')

    # Assets table
    c.execute('''
        CREATE TABLE IF NOT EXISTS assets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            symbol TEXT NOT NULL,
            type TEXT NOT NULL,
            amount REAL NOT NULL,
            value REAL NOT NULL,
            purchase_price REAL DEFAULT 0,
            notes TEXT DEFAULT '',
            last_updated TEXT DEFAULT CURRENT_TIMESTAMP,
            source TEXT DEFAULT 'manual'
        )
    ''')
    
    # Portfolio history table
    c.execute('''
        CREATE TABLE IF NOT EXISTS portfolio_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            total_value REAL NOT NULL,
            etf_value REAL NOT NULL,
            crypto_value REAL NOT NULL,
            commodity_value REAL NOT NULL,
            stock_value REAL DEFAULT 0,
            UNIQUE(date)
        )
    ''')

    # Asset price history table
    c.execute('''
        CREATE TABLE IF NOT EXISTS asset_price_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            asset_id INTEGER NOT NULL,
            symbol TEXT NOT NULL,
            price REAL NOT NULL,
            date TEXT NOT NULL,
            FOREIGN KEY (asset_id) REFERENCES assets (id) ON DELETE CASCADE
        )
    ''')

    # Price alerts table
    c.execute('''
        CREATE TABLE IF NOT EXISTS price_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            asset_id INTEGER NOT NULL,
            symbol TEXT NOT NULL,
            target_price REAL NOT NULL,
            condition TEXT NOT NULL,
            is_active INTEGER DEFAULT 1,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (asset_id) REFERENCES assets (id) ON DELETE CASCADE
        )
    ''')
    
    # API Connections table
    c.execute('''
        CREATE TABLE IF NOT EXISTS api_connections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL UNIQUE,
            api_key TEXT,
            api_secret TEXT,
            is_connected INTEGER DEFAULT 0,
            last_sync TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            config TEXT,
            display_order INTEGER DEFAULT 0
        )
    ''')

    # Transactions table
    c.execute('''
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            asset_id INTEGER,
            type TEXT NOT NULL,
            symbol TEXT,
            quantity REAL,
            price_per_unit REAL,
            total_value REAL NOT NULL,
            currency TEXT DEFAULT 'EUR',
            fees REAL DEFAULT 0,
            notes TEXT,
            transaction_date TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (asset_id) REFERENCES assets (id) ON DELETE SET NULL
        )
    ''')

    # Goals table
    c.execute('''
        CREATE TABLE IF NOT EXISTS goals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            target_amount REAL NOT NULL,
            current_amount REAL DEFAULT 0,
            target_date TEXT,
            status TEXT DEFAULT 'active',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            completed_at TEXT
        )
    ''')

    # Retirement scenarios table
    c.execute('''
        CREATE TABLE IF NOT EXISTS retirement_scenarios (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            current_age INTEGER NOT NULL,
            retirement_age INTEGER NOT NULL,
            current_savings REAL NOT NULL,
            monthly_contribution REAL NOT NULL,
            expected_return_rate REAL NOT NULL,
            projected_savings REAL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            last_calculated TEXT
        )
    ''')

    # PHASE 1: Analytics & Insights Tables

    # Dividend payments table (with Dutch tax tracking)
    c.execute('''
        CREATE TABLE IF NOT EXISTS dividend_payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            asset_id INTEGER NOT NULL,
            symbol TEXT NOT NULL,
            amount_per_share REAL NOT NULL,
            total_amount REAL NOT NULL,
            payment_date TEXT NOT NULL,
            ex_dividend_date TEXT,
            record_date TEXT,
            currency TEXT DEFAULT 'EUR',
            dividend_type TEXT DEFAULT 'regular',
            source_country TEXT DEFAULT 'NL',
            withholding_tax_rate REAL DEFAULT 0,
            withholding_tax_amount REAL DEFAULT 0,
            net_amount REAL,
            notes TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (asset_id) REFERENCES assets (id) ON DELETE CASCADE
        )
    ''')
    c.execute('CREATE INDEX IF NOT EXISTS idx_dividend_asset ON dividend_payments(asset_id)')
    c.execute('CREATE INDEX IF NOT EXISTS idx_dividend_date ON dividend_payments(payment_date)')

    # Add Dutch tax fields to existing dividend_payments if they don't exist
    try:
        c.execute('ALTER TABLE dividend_payments ADD COLUMN source_country TEXT DEFAULT "NL"')
    except sqlite3.OperationalError:
        pass
    try:
        c.execute('ALTER TABLE dividend_payments ADD COLUMN withholding_tax_rate REAL DEFAULT 0')
    except sqlite3.OperationalError:
        pass
    try:
        c.execute('ALTER TABLE dividend_payments ADD COLUMN withholding_tax_amount REAL DEFAULT 0')
    except sqlite3.OperationalError:
        pass
    try:
        c.execute('ALTER TABLE dividend_payments ADD COLUMN net_amount REAL')
    except sqlite3.OperationalError:
        pass

    # Benchmarks table
    c.execute('''
        CREATE TABLE IF NOT EXISTS benchmarks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            symbol TEXT UNIQUE NOT NULL,
            description TEXT,
            is_active INTEGER DEFAULT 1,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # Pre-populate benchmarks
    benchmarks_data = [
        ('S&P 500', '^GSPC', 'US large-cap stocks'),
        ('MSCI World', 'URTH', 'Global developed markets'),
        ('NASDAQ Composite', '^IXIC', 'US tech-heavy index'),
        ('Euro Stoxx 50', '^STOXX50E', 'European blue-chip stocks'),
        ('AEX', '^AEX', 'Amsterdam Exchange Index')
    ]
    for name, symbol, description in benchmarks_data:
        c.execute('INSERT OR IGNORE INTO benchmarks (name, symbol, description) VALUES (?, ?, ?)',
                  (name, symbol, description))

    # Benchmark history table
    c.execute('''
        CREATE TABLE IF NOT EXISTS benchmark_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            benchmark_id INTEGER NOT NULL,
            symbol TEXT NOT NULL,
            price REAL NOT NULL,
            date TEXT NOT NULL,
            FOREIGN KEY (benchmark_id) REFERENCES benchmarks (id) ON DELETE CASCADE
        )
    ''')
    c.execute('CREATE INDEX IF NOT EXISTS idx_benchmark_history_symbol_date ON benchmark_history(symbol, date)')

    # Asset sectors table
    c.execute('''
        CREATE TABLE IF NOT EXISTS asset_sectors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            asset_id INTEGER NOT NULL UNIQUE,
            sector TEXT,
            industry TEXT,
            geography TEXT,
            last_updated TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (asset_id) REFERENCES assets (id) ON DELETE CASCADE
        )
    ''')

    # Portfolio snapshots table (for TWR calculation)
    c.execute('''
        CREATE TABLE IF NOT EXISTS portfolio_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL UNIQUE,
            total_value REAL NOT NULL,
            total_invested REAL,
            cash_flow REAL,
            benchmark_value REAL,
            notes TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # Box 3 wealth snapshots (Dutch tax - January 1st snapshots)
    c.execute('''
        CREATE TABLE IF NOT EXISTS box3_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            snapshot_date TEXT NOT NULL UNIQUE,
            year INTEGER NOT NULL,
            total_wealth REAL NOT NULL,
            tax_free_allowance REAL DEFAULT 57000,
            taxable_wealth REAL,
            bracket1_amount REAL,
            bracket1_rate REAL,
            bracket2_amount REAL,
            bracket2_rate REAL,
            bracket3_amount REAL,
            bracket3_rate REAL,
            deemed_return REAL,
            tax_rate REAL DEFAULT 0.36,
            estimated_tax REAL,
            notes TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # ALTER TABLE to add new columns to existing tables
    # Transactions table extensions
    try:
        c.execute('ALTER TABLE transactions ADD COLUMN tax_lot_id TEXT')
    except sqlite3.OperationalError:
        pass  # Column already exists

    try:
        c.execute('ALTER TABLE transactions ADD COLUMN wash_sale_disallowed REAL DEFAULT 0')
    except sqlite3.OperationalError:
        pass

    try:
        c.execute('ALTER TABLE transactions ADD COLUMN is_reinvested_dividend INTEGER DEFAULT 0')
    except sqlite3.OperationalError:
        pass

    # Assets table extensions
    try:
        c.execute('ALTER TABLE assets ADD COLUMN dividend_yield REAL')
    except sqlite3.OperationalError:
        pass

    try:
        c.execute('ALTER TABLE assets ADD COLUMN next_ex_date TEXT')
    except sqlite3.OperationalError:
        pass

    try:
        c.execute('ALTER TABLE assets ADD COLUMN payment_frequency TEXT')
    except sqlite3.OperationalError:
        pass

    try:
        c.execute('ALTER TABLE assets ADD COLUMN sector TEXT')
    except sqlite3.OperationalError:
        pass

    try:
        c.execute('ALTER TABLE assets ADD COLUMN geography TEXT')
    except sqlite3.OperationalError:
        pass

    # Add user_id columns to tables for multi-user support
    try:
        c.execute('ALTER TABLE assets ADD COLUMN user_id INTEGER REFERENCES users(id)')
    except sqlite3.OperationalError:
        pass

    try:
        c.execute('ALTER TABLE portfolio_history ADD COLUMN user_id INTEGER REFERENCES users(id)')
    except sqlite3.OperationalError:
        pass

    try:
        c.execute('ALTER TABLE transactions ADD COLUMN user_id INTEGER REFERENCES users(id)')
    except sqlite3.OperationalError:
        pass

    try:
        c.execute('ALTER TABLE goals ADD COLUMN user_id INTEGER REFERENCES users(id)')
    except sqlite3.OperationalError:
        pass

    try:
        c.execute('ALTER TABLE api_connections ADD COLUMN user_id INTEGER REFERENCES users(id)')
    except sqlite3.OperationalError:
        pass

    try:
        c.execute('ALTER TABLE price_alerts ADD COLUMN user_id INTEGER REFERENCES users(id)')
    except sqlite3.OperationalError:
        pass

    try:
        c.execute('ALTER TABLE dividend_payments ADD COLUMN user_id INTEGER REFERENCES users(id)')
    except sqlite3.OperationalError:
        pass

    try:
        c.execute('ALTER TABLE retirement_scenarios ADD COLUMN user_id INTEGER REFERENCES users(id)')
    except sqlite3.OperationalError:
        pass

    try:
        c.execute('ALTER TABLE portfolio_snapshots ADD COLUMN user_id INTEGER REFERENCES users(id)')
    except sqlite3.OperationalError:
        pass

    try:
        c.execute('ALTER TABLE box3_snapshots ADD COLUMN user_id INTEGER REFERENCES users(id)')
    except sqlite3.OperationalError:
        pass

    # Create indexes for user_id columns for better query performance
    try:
        c.execute('CREATE INDEX IF NOT EXISTS idx_assets_user_id ON assets(user_id)')
    except sqlite3.OperationalError:
        pass

    try:
        c.execute('CREATE INDEX IF NOT EXISTS idx_portfolio_history_user_id ON portfolio_history(user_id)')
    except sqlite3.OperationalError:
        pass

    try:
        c.execute('CREATE INDEX IF NOT EXISTS idx_transactions_user_id ON transactions(user_id)')
    except sqlite3.OperationalError:
        pass

    # Initialize API connection slots
    platforms = ['trading212', 'bitvavo']
    for platform in platforms:
        c.execute('INSERT OR IGNORE INTO api_connections (platform) VALUES (?)', (platform,))

    # Check if we need to add demo data
    c.execute('SELECT COUNT(*) FROM assets')
    count = c.fetchone()[0]

    if count == 0:
        print("Adding your portfolio assets...")
        # Format: (name, symbol, type, amount, value, purchase_price, notes, source)
        demo_assets = [
            ('VWCE', 'VWCE', 'ETF', 100.0, 11050.0, 0, '', 'manual'),
            ('XLKS', 'XLKS', 'ETF', 20.0, 3588.0, 0, '', 'manual'),
            ('QUTM', 'QUTM', 'ETF', 40.0, 3399.0, 0, '', 'manual'),
            ('NUKL', 'NUKL', 'ETF', 37.0, 3512.0, 0, '', 'manual'),
            ('VGWE', 'VGWE', 'ETF', 20.0, 2497.0, 0, '', 'manual'),
            ('Bitcoin', 'BTC', 'Crypto', 0.01, 900.0, 0, '', 'manual'),
            ('Ethereum', 'ETH', 'Crypto', 0.2, 600.0, 0, '', 'manual'),
            ('Gold', 'GOLD', 'Commodity', 13.5, 876.0, 0, '', 'manual'),
            ('Silver', 'SILVER', 'Commodity', 1472.0, 1252.0, 0, '', 'manual')
        ]

        for asset in demo_assets:
            name, symbol, asset_type, amount, value, purchase_price, notes, source = asset
            # Get sector and geography for charts
            sector, geography = auto_detect_sector_geography(symbol, asset_type)
            c.execute('''INSERT INTO assets
                         (name, symbol, type, amount, value, purchase_price, notes, last_updated, source, sector, geography)
                         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                      (name, symbol, asset_type, amount, value, purchase_price, notes, datetime.now().isoformat(), source, sector, geography))

        print("[OK] Added 9 assets to your portfolio!")

    conn.commit()
    conn.close()

init_db()

# Price fetching functions
def fetch_crypto_price(symbol):
    """Fetch cryptocurrency price from CoinGecko API"""
    try:
        coin_map = {
            'BTC': 'bitcoin',
            'ETH': 'ethereum',
            'BITCOIN': 'bitcoin',
            'ETHEREUM': 'ethereum',
            'ADA': 'cardano',
            'DOT': 'polkadot',
            'SOL': 'solana',
            'XRP': 'ripple',
            'DOGE': 'dogecoin',
            'MATIC': 'matic-network'
        }
        coin_id = coin_map.get(symbol.upper(), symbol.lower())

        url = f'https://api.coingecko.com/api/v3/simple/price?ids={coin_id}&vs_currencies=eur'
        req = urllib.request.Request(url)
        req.add_header('User-Agent', 'WealthSync/1.0')

        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode())
            price = data.get(coin_id, {}).get('eur')
            if price:
                print(f"  [OK] Fetched {symbol}: EUR{price:,.2f}")
            return price
    except Exception as e:
        print(f"  [ERROR] Error fetching {symbol}: {e}")
        return None

def fetch_stock_price(symbol):
    """Fetch stock price from Yahoo Finance (free, no API key needed)"""
    try:
        # Using Yahoo Finance query API
        url = f'https://query1.finance.yahoo.com/v8/finance/chart/{symbol}'
        req = urllib.request.Request(url)
        req.add_header('User-Agent', 'Mozilla/5.0')

        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode())
            price = data['chart']['result'][0]['meta']['regularMarketPrice']
            currency = data['chart']['result'][0]['meta'].get('currency', 'EUR')

            # Convert to EUR if needed
            if currency != 'EUR':
                price = convert_to_eur(price, currency)

            if price:
                print(f"  [OK] Fetched {symbol}: EUR{price:,.2f}")
            return price
    except Exception as e:
        print(f"  [ERROR] Error fetching stock {symbol}: {e}")
        return None

def fetch_asset_name(symbol):
    """Fetch the full name of an asset from Yahoo Finance"""
    try:
        # Try common European exchange suffixes for stocks/ETFs
        # .L = London, .AS = Amsterdam, .DE = Germany, .PA = Paris, .MI = Milan
        # Try European exchanges FIRST since Trading 212 is European, then try base ticker
        symbols_to_try = [f"{symbol}.L", f"{symbol}.AS", f"{symbol}.DE", f"{symbol}.PA", f"{symbol}.MI", symbol]

        for test_symbol in symbols_to_try:
            try:
                url = f'https://query1.finance.yahoo.com/v8/finance/chart/{test_symbol}'
                req = urllib.request.Request(url)
                req.add_header('User-Agent', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36')

                with urllib.request.urlopen(req, timeout=5) as response:
                    data = json.loads(response.read().decode())
                    # Get the long name from meta data
                    meta = data['chart']['result'][0]['meta']
                    name = meta.get('longName') or meta.get('shortName') or symbol
                    if name and name != test_symbol:
                        print(f"      [OK] Found name for {symbol} on {test_symbol}: {name}")
                        return name
            except Exception as e:
                continue

        # If all attempts fail, return the symbol itself
        print(f"      [WARNING] Could not find name for {symbol}, using ticker")
        return symbol
    except Exception as e:
        return symbol  # Fallback to symbol if fetch fails

def fetch_commodity_price(symbol):
    """Fetch commodity prices (gold/silver) from metals-api or similar"""
    try:
        # Using gold-api.com free tier (or we can use another source)
        if symbol.upper() in ['GOLD', 'XAU']:
            # Gold price per troy ounce in EUR
            url = 'https://www.goldapi.io/api/XAU/EUR'
            # For free alternative, using marketstack or other
            # For now, using a simple approach via Yahoo Finance
            return fetch_stock_price('GC=F')  # Gold futures
        elif symbol.upper() in ['SILVER', 'XAG']:
            return fetch_stock_price('SI=F')  # Silver futures
        else:
            return None
    except Exception as e:
        print(f"  [ERROR] Error fetching commodity {symbol}: {e}")
        return None

def convert_to_eur(amount, from_currency):
    """Convert currency to EUR using exchangerate-api (free tier)"""
    try:
        url = f'https://api.exchangerate-api.com/v4/latest/{from_currency}'
        req = urllib.request.Request(url)

        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode())
            rate = data['rates'].get('EUR', 1)
            return amount * rate
    except:
        # Fallback rates if API fails
        fallback_rates = {
            'USD': 0.92,
            'GBP': 1.17,
            'JPY': 0.0062,
            'CHF': 1.05
        }
        return amount * fallback_rates.get(from_currency, 1)

def check_price_alerts(cursor, asset_id, symbol, current_price):
    """Check if any price alerts are triggered"""
    cursor.execute('''SELECT id, target_price, condition
                      FROM price_alerts
                      WHERE asset_id = ? AND is_active = 1''', (asset_id,))
    alerts = cursor.fetchall()

    triggered = []
    for alert_id, target_price, condition in alerts:
        if condition == 'above' and current_price >= target_price:
            triggered.append(f"[ALERT] {symbol} reached EUR{current_price:.2f} (target: EUR{target_price:.2f})")
            cursor.execute('UPDATE price_alerts SET is_active = 0 WHERE id = ?', (alert_id,))
        elif condition == 'below' and current_price <= target_price:
            triggered.append(f"[ALERT] {symbol} dropped to EUR{current_price:.2f} (target: EUR{target_price:.2f})")
            cursor.execute('UPDATE price_alerts SET is_active = 0 WHERE id = ?', (alert_id,))

    for msg in triggered:
        print(msg)

    return triggered

def update_crypto_prices():
    """Update all cryptocurrency prices"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()
    c.execute("SELECT id, symbol, amount FROM assets WHERE type = 'Crypto'")
    crypto_assets = c.fetchall()

    updated = 0
    for asset_id, symbol, amount in crypto_assets:
        price_per_unit = fetch_crypto_price(symbol)
        if price_per_unit:
            new_value = price_per_unit * amount
            c.execute('UPDATE assets SET value = ?, last_updated = ? WHERE id = ?',
                     (new_value, datetime.now().isoformat(), asset_id))

            # Save price history
            c.execute('''INSERT INTO asset_price_history (asset_id, symbol, price, date)
                         VALUES (?, ?, ?, ?)''',
                     (asset_id, symbol, price_per_unit, datetime.now().isoformat()))

            # Check price alerts
            check_price_alerts(c, asset_id, symbol, price_per_unit)

            updated += 1
            print(f"  → Updated {symbol}: €{new_value:.2f}")
        time.sleep(1)

    conn.commit()
    conn.close()
    return updated

# Trading 212 API Integration
def sync_trading212():
    """Sync portfolio from Trading 212 API"""
    import base64

    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    c.execute('SELECT api_key, api_secret, is_connected, user_id FROM api_connections WHERE platform = ?', ('trading212',))
    result = c.fetchone()

    if not result or not result[0] or result[2] == 0:
        conn.close()
        return {'success': False, 'error': 'Trading 212 not connected'}

    api_key = result[0]
    api_secret = result[1] or ''
    user_id = result[3]

    try:
        print("  [SYNC] Fetching Trading 212 portfolio...")

        # Trading 212 uses Basic authentication with api_key:api_secret
        credentials = f"{api_key}:{api_secret}"
        encoded_credentials = base64.b64encode(credentials.encode()).decode()

        url = 'https://live.trading212.com/api/v0/equity/portfolio'
        req = urllib.request.Request(url)
        req.add_header('Authorization', f'Basic {encoded_credentials}')
        req.add_header('User-Agent', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')
        req.add_header('Accept', 'application/json')
        
        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode())
        
        c.execute("DELETE FROM assets WHERE source = 'trading212'")
        
        synced = 0
        for position in data:
            # Debug: print first position to see all available fields
            if synced == 0:
                print(f"  [DEBUG] Available fields: {list(position.keys())}")

            ticker_raw = position.get('ticker')
            quantity = position.get('quantity', 0)
            current_price = position.get('currentPrice', 0)
            average_price = position.get('averagePrice', 0)

            # Debug first position
            if synced == 0:
                print(f"  [DEBUG] Sample position data:")
                print(f"     Ticker: {ticker_raw}")
                print(f"     Quantity: {quantity}")
                print(f"     Current Price: {current_price}")
                print(f"     Average Price: {average_price}")

            # Clean up ticker symbol - remove Trading 212 suffixes
            ticker = ticker_raw
            if ticker_raw:
                # Remove Trading 212 exchange suffixes
                # Common patterns: NUKLd_EQ, VWCEe_EQ, WSLVm_EQ, XLKSm_EQ
                # The letter before _EQ is the exchange code (d, e, m, s, etc.)
                if '_EQ' in ticker_raw:
                    # Remove _EQ and everything after it
                    ticker = ticker_raw.split('_EQ')[0]
                    # Remove single trailing lowercase letter (exchange code)
                    # Only remove if it's preceded by an uppercase letter
                    if len(ticker) > 1 and ticker[-1].islower() and ticker[-2].isupper():
                        ticker = ticker[:-1]

            # Fetch proper asset name from Yahoo Finance
            name = fetch_asset_name(ticker)

            # Detect asset type - check if it's a commodity ETF
            asset_type = 'ETF'  # Default
            name_lower = name.lower()
            ticker_lower = ticker.lower()

            # Check for gold/silver/platinum/palladium ETFs
            commodity_keywords = ['gold', 'silver', 'platinum', 'palladium', 'physical gold', 'physical silver']
            if any(keyword in name_lower for keyword in commodity_keywords):
                asset_type = 'Commodity'
            # Also check ticker symbols for common commodity ETF patterns
            elif ticker_lower in ['gld', 'slv', 'gldm', 'pplt', 'pall', 'wgld', 'wslv', 'sgld', 'sslv']:
                asset_type = 'Commodity'

            if quantity > 0:
                value = quantity * current_price
                purchase_price = quantity * average_price

                # Get sector and geography for charts
                sector, geography = auto_detect_sector_geography(ticker, asset_type)

                c.execute('''INSERT INTO assets
                             (name, symbol, type, amount, value, purchase_price, notes, last_updated, source, user_id, sector, geography)
                             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                          (name, ticker, asset_type, quantity, value, purchase_price,
                           'Trading 212', datetime.now().isoformat(), 'trading212', user_id, sector, geography))
                synced += 1
                type_label = '[COMMODITY]' if asset_type == 'Commodity' else '[ETF]'
                print(f"    [OK] Synced {ticker} ({asset_type}): {quantity} shares = EUR{value:.2f} {type_label}")
        
        c.execute('UPDATE api_connections SET last_sync = ? WHERE platform = ?',
                 (datetime.now().isoformat(), 'trading212'))
        
        conn.commit()
        conn.close()
        
        print(f"  [SUCCESS] Trading 212: Synced {synced} positions")
        return {'success': True, 'synced': synced}
        
    except urllib.error.HTTPError as e:
        conn.close()
        # Read the error response body for more details
        try:
            error_body = e.read().decode('utf-8')
            print(f"  [ERROR] Trading 212 API error: {e.code}")
            print(f"  📄 Error details: {error_body}")
            error_msg = f"API Error: {e.code} - {error_body if error_body else 'Invalid credentials'}"
        except:
            error_msg = f"API Error: {e.code} - Invalid credentials"
        print(f"  [ERROR] {error_msg}")
        return {'success': False, 'error': error_msg}
    except Exception as e:
        conn.close()
        error_msg = f"Error: {str(e)}"
        print(f"  [ERROR] {error_msg}")
        return {'success': False, 'error': error_msg}

def backfill_trading212_history():
    """Fetch historical transactions from Trading 212 and backfill portfolio history"""
    import base64
    from collections import defaultdict

    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    c.execute('SELECT api_key, api_secret, is_connected FROM api_connections WHERE platform = ?', ('trading212',))
    result = c.fetchone()

    if not result or not result[0] or result[2] == 0:
        conn.close()
        return {'success': False, 'error': 'Trading 212 not connected'}

    api_key = result[0]
    api_secret = result[1] or ''

    try:
        print("  [FETCH] Fetching Trading 212 order history...")
        print("  [WAIT] Waiting 3 seconds to avoid rate limits...")
        time.sleep(3)  # Wait to avoid rate limiting

        # Trading 212 uses Basic authentication
        credentials = f"{api_key}:{api_secret}"
        encoded_credentials = base64.b64encode(credentials.encode()).decode()

        # Fetch all orders with pagination (Trading 212 limit is 50 per request)
        all_transactions = []
        cursor = None
        page = 1

        while True:
            # Build URL with pagination - use /orders endpoint for equity trades
            url = 'https://live.trading212.com/api/v0/equity/history/orders?limit=50'
            if cursor:
                url += f'&cursor={cursor}'

            req = urllib.request.Request(url)
            req.add_header('Authorization', f'Basic {encoded_credentials}')
            req.add_header('User-Agent', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36')
            req.add_header('Accept', 'application/json')

            with urllib.request.urlopen(req, timeout=15) as response:
                data = json.loads(response.read().decode())

            # Trading 212 returns {items: [...], nextPagePath: "..."}
            transactions_page = data.get('items', data if isinstance(data, list) else [])
            all_transactions.extend(transactions_page)

            print(f"    📄 Page {page}: {len(transactions_page)} transactions")

            # Check for next page
            next_page = data.get('nextPagePath')
            if not next_page or len(transactions_page) == 0:
                break

            # Extract cursor from nextPagePath (e.g., "/api/v0/equity/history/transactions?cursor=abc&limit=50")
            if 'cursor=' in next_page:
                cursor = next_page.split('cursor=')[1].split('&')[0]
            else:
                break

            page += 1
            time.sleep(2)  # Rate limiting - wait 2s between requests to avoid 429 errors

        transactions = all_transactions

        if not transactions:
            print("  [WARNING] No historical transactions found")
            conn.close()
            return {'success': True, 'message': 'No transactions to backfill'}

        print(f"  [INFO] Found {len(transactions)} total transactions")

        # Debug: show first transaction structure
        if transactions:
            print(f"  [DEBUG] Sample transaction fields: {list(transactions[0].keys())}")
            print(f"  [DEBUG] Sample transaction: {transactions[0]}")

        # Group transactions by date and reconstruct portfolio over time
        # We'll build a day-by-day view of holdings
        holdings_by_date = defaultdict(lambda: defaultdict(float))  # {date: {ticker: quantity}}

        for txn in sorted(transactions, key=lambda x: x.get('dateCreated', '')):
            date_str = txn.get('dateCreated', '')[:10]  # Extract YYYY-MM-DD

            # Skip transactions without valid dates
            if not date_str or len(date_str) != 10:
                continue

            ticker_raw = txn.get('ticker', '')
            action = txn.get('action', '')  # 'Market buy', 'Market sell', etc.
            quantity = float(txn.get('quantity', 0))

            # Skip if no ticker or quantity
            if not ticker_raw or quantity == 0:
                continue

            # Clean up ticker
            ticker = ticker_raw
            if '_EQ' in ticker_raw:
                ticker = ticker_raw.split('_EQ')[0]
                if len(ticker) > 1 and ticker[-1].islower() and ticker[-2].isupper():
                    ticker = ticker[:-1]

            # Update holdings based on action
            if 'buy' in action.lower():
                holdings_by_date[date_str][ticker] += quantity
            elif 'sell' in action.lower():
                holdings_by_date[date_str][ticker] -= quantity

        # Check if we have any valid transaction dates
        if not holdings_by_date:
            print("  [WARNING] No valid transactions with dates found")
            conn.close()
            return {'success': True, 'message': 'No valid transactions to backfill'}

        # Now calculate portfolio value for each day
        print("  [CALC] Calculating historical portfolio values...")

        # Get the earliest transaction date
        earliest_date = min(holdings_by_date.keys())
        latest_date = datetime.now().date().isoformat()

        # Build cumulative holdings day by day
        cumulative_holdings = defaultdict(float)
        current_date = datetime.fromisoformat(earliest_date)
        end_date = datetime.fromisoformat(latest_date)

        backfilled = 0
        while current_date <= end_date:
            date_str = current_date.isoformat()

            # Update holdings if there were transactions on this day
            if date_str in holdings_by_date:
                for ticker, qty_change in holdings_by_date[date_str].items():
                    cumulative_holdings[ticker] += qty_change
                    if cumulative_holdings[ticker] <= 0:
                        del cumulative_holdings[ticker]

            # Calculate total portfolio value for this day
            total_value = 0
            for ticker, quantity in cumulative_holdings.items():
                # Fetch historical price for this ticker on this date
                price = fetch_historical_price(ticker, date_str)
                if price:
                    total_value += quantity * price

            # Only insert if we have holdings and value
            if total_value > 0:
                # Check if this date already exists
                c.execute('SELECT id FROM portfolio_history WHERE date = ?', (date_str,))
                if not c.fetchone():
                    c.execute('''INSERT INTO portfolio_history (date, total_value)
                                 VALUES (?, ?)''', (date_str, total_value))
                    backfilled += 1

                    if backfilled % 30 == 0:  # Progress update every 30 days
                        print(f"    [PROGRESS] Processed {backfilled} days...")

            current_date += timedelta(days=1)

        conn.commit()
        conn.close()

        print(f"  [SUCCESS] Backfilled {backfilled} days of portfolio history")
        return {'success': True, 'backfilled': backfilled}

    except urllib.error.HTTPError as e:
        conn.close()
        try:
            error_body = e.read().decode('utf-8')
            print(f"  [ERROR] Trading 212 API error: {e.code}")
            print(f"  📄 Error details: {error_body}")

            # Special message for rate limiting
            if e.code == 429:
                error_msg = "Rate limit exceeded. Trading 212 has strict API limits. Please wait 10-15 minutes before trying again, or try during off-peak hours."
            else:
                error_msg = f"API Error: {e.code} - {error_body}"
        except:
            error_msg = f"API Error: {e.code}"
        print(f"  [ERROR] {error_msg}")
        return {'success': False, 'error': error_msg}
    except Exception as e:
        conn.close()
        error_msg = f"Error: {str(e)}"
        print(f"  [ERROR] {error_msg}")
        return {'success': False, 'error': error_msg}

def import_trading212_csv(csv_content):
    """Import Trading 212 transaction history from CSV and backfill portfolio history"""
    import csv
    from io import StringIO
    from collections import defaultdict

    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    try:
        # First, clear existing historical data from previous imports
        print("  [CLEAN] Clearing existing portfolio history...")
        c.execute('DELETE FROM portfolio_history WHERE date < ?', (datetime.now().date().isoformat(),))
        deleted = c.rowcount
        print(f"     Deleted {deleted} old entries")

        print("  📄 Parsing Trading 212 CSV...")

        # Auto-detect delimiter (tab or comma)
        # Check first line to see if it has tabs or commas
        first_line = csv_content.split('\n')[0] if csv_content else ''
        delimiter = '\t' if '\t' in first_line else ','

        print(f"  [DEBUG] Detected delimiter: {'tab' if delimiter == '\\t' else 'comma'}")

        # Parse CSV with detected delimiter
        csv_reader = csv.DictReader(StringIO(csv_content), delimiter=delimiter)
        transactions = list(csv_reader)

        print(f"  [INFO] Found {len(transactions)} transactions in CSV")

        # Debug: show first transaction and available columns
        if transactions:
            print(f"  [DEBUG] CSV columns: {list(transactions[0].keys())}")
            print(f"  [DEBUG] Sample row: {transactions[0]}")

        # Group transactions by date and reconstruct portfolio over time
        holdings_by_date = defaultdict(lambda: defaultdict(float))

        txn_count = 0
        for txn in transactions:
            # Extract data from CSV
            action = txn.get('Action', '')
            time_str = txn.get('Time', '')
            ticker = txn.get('Ticker', '').strip()
            shares = txn.get('No. of shares', '0')

            # Parse date (format: "6-10-2025 07:04" or "05-01-2026 12:34")
            try:
                date_str = time_str.split(' ')[0]  # Get "6-10-2025" or "05-01-2026"
                parts = date_str.split('-')

                # Detect format: if all parts are 2-4 digits, check which is year
                if len(parts) == 3:
                    # If first part is 4 digits, format is YYYY-MM-DD
                    if len(parts[0]) == 4:
                        year, month, day = parts
                    # If last part is 4 digits, format is DD-MM-YYYY
                    elif len(parts[2]) == 4:
                        day, month, year = parts
                    # Otherwise assume D-M-YYYY or DD-MM-YYYY
                    else:
                        day, month, year = parts

                    date_formatted = f"{year}-{month.zfill(2)}-{day.zfill(2)}"
                else:
                    continue
            except Exception as e:
                print(f"    [WARNING] Failed to parse date '{time_str}': {e}")
                continue

            # Parse quantity
            try:
                quantity = float(shares.replace(',', '.'))
            except:
                continue

            # Skip if no ticker or quantity
            if not ticker or quantity == 0:
                continue

            txn_count += 1
            # Debug first 5 and last 5 transactions
            if txn_count <= 5 or txn_count >= len(transactions) - 5:
                print(f"    Txn {txn_count}: {date_formatted} - {action} {quantity:.4f} {ticker}")

            # Update holdings based on action
            if 'buy' in action.lower():
                holdings_by_date[date_formatted][ticker] += quantity
            elif 'sell' in action.lower():
                holdings_by_date[date_formatted][ticker] -= quantity

        print(f"  [INFO] Processed {txn_count} valid transactions")

        if not holdings_by_date:
            print("  [WARNING] No valid transactions found in CSV")
            conn.close()
            return {'success': True, 'message': 'No valid transactions to backfill'}

        # Now calculate portfolio value for each day
        print("  [CALC] Calculating historical portfolio values...")

        earliest_date = min(holdings_by_date.keys())
        latest_date = datetime.now().date().isoformat()

        print(f"  [INFO] Date range: {earliest_date} to {latest_date}")
        print(f"  [INFO] Transaction dates found: {len(holdings_by_date)} days with trades")
        print(f"  [DEBUG] Transaction dates: {sorted(holdings_by_date.keys())}")
        print(f"  [DEBUG] Holdings by date structure: {dict(holdings_by_date)}")

        # Build cumulative holdings day by day
        cumulative_holdings = defaultdict(float)
        last_known_prices = {}  # Cache of last successful price for each ticker
        current_date = datetime.fromisoformat(earliest_date)
        end_date = datetime.fromisoformat(latest_date)

        backfilled = 0
        first_day_checked = False
        days_checked = 0
        while current_date <= end_date:
            date_str = current_date.date().isoformat()  # Remove time component to match holdings_by_date keys
            days_checked += 1

            # Debug first few days
            if days_checked <= 3:
                print(f"  [DEBUG] Day {days_checked}: checking '{date_str}' (type: {type(date_str).__name__})")
                print(f"      Is in holdings_by_date? {date_str in holdings_by_date}")
                print(f"      Holdings keys: {list(holdings_by_date.keys())[:3]}")

            # Update holdings if there were transactions on this day
            if date_str in holdings_by_date:
                print(f"  [PROCESS] Processing transaction day {date_str}: {dict(holdings_by_date[date_str])}")
                for ticker, qty_change in holdings_by_date[date_str].items():
                    cumulative_holdings[ticker] += qty_change
                    print(f"    {ticker}: {qty_change:+.10f} -> total: {cumulative_holdings[ticker]:.10f}")
                    if cumulative_holdings[ticker] <= 0:
                        print(f"    [WARNING] Deleting {ticker} (quantity <= 0)")
                        del cumulative_holdings[ticker]

            # Calculate total portfolio value for this day (broken down by type)
            total_value = 0
            etf_value = 0
            crypto_value = 0
            commodity_value = 0
            stock_value = 0
            failed_tickers = []

            for ticker, quantity in cumulative_holdings.items():
                # Try to fetch historical price for this ticker on this date
                price = fetch_historical_price(ticker, date_str)

                # If no price found (weekend/holiday), use last known price
                if not price and ticker in last_known_prices:
                    price = last_known_prices[ticker]
                    # Note: Not printing for every weekend - too verbose

                if price:
                    # Update cache with successful price
                    last_known_prices[ticker] = price

                    asset_value = quantity * price
                    total_value += asset_value

                    # Categorize by type (check if it's a commodity based on known tickers)
                    # We'll default to ETF since most Trading 212 assets are ETFs
                    if ticker in ['WGLD', 'WSLV', 'GLD', 'SLV']:
                        commodity_value += asset_value
                    elif ticker in ['BTC', 'ETH']:
                        crypto_value += asset_value
                    else:
                        etf_value += asset_value  # Default to ETF
                else:
                    failed_tickers.append(ticker)

            # Debug on first day with holdings
            if cumulative_holdings and not first_day_checked:
                print(f"  [DEBUG] First day with holdings ({date_str}): {dict(cumulative_holdings)}")
                if failed_tickers:
                    print(f"  [WARNING] Failed to fetch prices for: {failed_tickers}")
                print(f"  [TOTAL] Total: EUR{total_value:.2f} (ETF: EUR{etf_value:.2f}, Commodity: EUR{commodity_value:.2f})")
                first_day_checked = True

            # Only insert if we have holdings and value
            if total_value > 0:
                # Check if this date already exists
                c.execute('SELECT id FROM portfolio_history WHERE date = ?', (date_str,))
                if not c.fetchone():
                    c.execute('''INSERT INTO portfolio_history
                                 (date, total_value, etf_value, crypto_value, commodity_value, stock_value)
                                 VALUES (?, ?, ?, ?, ?, ?)''',
                              (date_str, total_value, etf_value, crypto_value, commodity_value, stock_value))
                    backfilled += 1

                    if backfilled % 10 == 0:
                        print(f"    [PROGRESS] Day {backfilled} ({date_str}): EUR{total_value:.2f}")
            elif cumulative_holdings:
                # We have holdings but total_value is 0 - this is the problem!
                print(f"  [WARNING] Holdings exist but total_value is EUR0 on {date_str}")
                print(f"     Holdings: {dict(cumulative_holdings)}")
                print(f"     Failed tickers: {failed_tickers}")
                print(f"     Last known prices: {last_known_prices}")

            current_date += timedelta(days=1)

        conn.commit()
        conn.close()

        print(f"  [INFO] Checked {days_checked} days total")
        print(f"  [SUCCESS] Backfilled {backfilled} days of portfolio history from CSV")
        return {'success': True, 'backfilled': backfilled}

    except Exception as e:
        conn.close()
        error_msg = f"Error: {str(e)}"
        print(f"  [ERROR] {error_msg}")
        return {'success': False, 'error': error_msg}

def fetch_historical_price(symbol, date):
    """Fetch historical price for a symbol on a specific date from Yahoo Finance"""
    try:
        # Convert date to timestamps
        date_obj = datetime.fromisoformat(date)
        period1 = int(date_obj.timestamp())
        period2 = period1 + 86400  # +1 day

        # Try with exchange suffixes
        symbols_to_try = [f"{symbol}.L", f"{symbol}.AS", f"{symbol}.DE", symbol]

        for test_symbol in symbols_to_try:
            try:
                url = f'https://query1.finance.yahoo.com/v8/finance/chart/{test_symbol}?period1={period1}&period2={period2}&interval=1d'
                req = urllib.request.Request(url)
                req.add_header('User-Agent', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36')

                with urllib.request.urlopen(req, timeout=5) as response:
                    data = json.loads(response.read().decode())

                    # Check for error in response
                    if 'chart' in data and 'error' in data['chart'] and data['chart']['error']:
                        continue

                    result = data['chart']['result'][0]

                    # Get close price
                    if 'indicators' in result and 'quote' in result['indicators']:
                        close_prices = result['indicators']['quote'][0].get('close', [])
                        if close_prices and close_prices[0] is not None:
                            price = close_prices[0]
                            return price
            except urllib.error.HTTPError as e:
                continue
            except urllib.error.URLError as e:
                continue
            except json.JSONDecodeError as e:
                continue
            except Exception as e:
                continue

        # Only print when we completely fail to find a price
        # (weekends/holidays will hit this but we handle with forward-fill)
        return None
    except Exception as e:
        print(f"   [FATAL] FATAL ERROR fetching {symbol} on {date}: {type(e).__name__}: {e}")
        return None

def fetch_crypto_historical_price(symbol, date):
    """Fetch historical crypto price from CoinGecko"""
    try:
        coin_map = {'BTC': 'bitcoin', 'ETH': 'ethereum', 'SOL': 'solana', 'ADA': 'cardano',
                    'DOT': 'polkadot', 'LINK': 'chainlink', 'XRP': 'ripple', 'DOGE': 'dogecoin',
                    'AVAX': 'avalanche-2', 'MATIC': 'matic-network', 'SHIB': 'shiba-inu'}
        coin_id = coin_map.get(symbol.upper())
        if not coin_id:
            return None
        date_obj = datetime.fromisoformat(date)
        date_str = date_obj.strftime('%d-%m-%Y')
        url = f'https://api.coingecko.com/api/v3/coins/{coin_id}/history?date={date_str}'
        req = urllib.request.Request(url)
        req.add_header('User-Agent', 'Mozilla/5.0')
        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode())
            eur_price = data['market_data']['current_price']['eur']
            return eur_price
    except Exception:
        return None

def backfill_missing_history(user_id=None):
    """Backfill missing portfolio history days using historical prices.
    Runs automatically on startup to fill gaps from server downtime."""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    # Get current assets with their quantities and types
    if user_id:
        c.execute('SELECT symbol, type, amount FROM assets WHERE user_id = ?', (user_id,))
    else:
        c.execute('SELECT symbol, type, amount FROM assets')
    assets = [{'symbol': r[0], 'type': r[1], 'amount': r[2]} for r in c.fetchall()]

    if not assets:
        conn.close()
        return {'success': False, 'message': 'No assets found'}

    # Find all dates that already have data (any total_value > 0)
    if user_id:
        c.execute('SELECT date FROM portfolio_history WHERE total_value > 0 AND user_id = ? ORDER BY date', (user_id,))
    else:
        c.execute('SELECT date FROM portfolio_history WHERE total_value > 0 ORDER BY date')
    existing_dates = set(row[0] for row in c.fetchall())

    # Find the overall range: from first entry to yesterday
    if user_id:
        c.execute('SELECT MIN(date) FROM portfolio_history WHERE user_id = ?', (user_id,))
    else:
        c.execute('SELECT MIN(date) FROM portfolio_history')
    first_date = c.fetchone()[0]

    if not first_date:
        conn.close()
        return {'success': False, 'message': 'No history found'}

    start_date = datetime.fromisoformat(first_date)
    end_date = datetime.now() - timedelta(days=1)  # Up to yesterday

    # Find which dates are missing
    missing_dates = []
    current_date = start_date
    while current_date <= end_date:
        date_str = current_date.strftime('%Y-%m-%d')
        if date_str not in existing_dates:
            missing_dates.append(date_str)
        current_date += timedelta(days=1)

    if not missing_dates:
        print("[BACKFILL] No missing dates found - history is complete!")
        conn.close()
        return {'success': True, 'backfilled': 0}

    print(f"[BACKFILL] Found {len(missing_dates)} missing days from {start_date.strftime('%Y-%m-%d')} to {end_date.strftime('%Y-%m-%d')}")
    print(f"[BACKFILL] Assets: {len(assets)}")

    # Cache for prices to avoid duplicate API calls
    price_cache = {}
    last_known_prices = {}
    backfilled = 0

    # Seed last_known_prices from the most recent existing date before the first gap
    # This ensures forward-fill works correctly from the start
    sorted_existing = sorted(existing_dates)
    if sorted_existing:
        seed_date = sorted_existing[0]
        for d in sorted_existing:
            if d < missing_dates[0]:
                seed_date = d
            else:
                break
        # Fetch prices for the seed date to initialize forward-fill
        for asset in assets:
            if asset['type'] == 'Crypto':
                price = fetch_crypto_historical_price(asset['symbol'], seed_date)
            else:
                price = fetch_historical_price(asset['symbol'], seed_date)
            if price is not None:
                last_known_prices[asset['symbol']] = price

    for date_str in missing_dates:
        etf_value = 0
        crypto_value = 0
        commodity_value = 0
        stock_value = 0

        for asset in assets:
            cache_key = f"{asset['symbol']}_{date_str}"

            if cache_key in price_cache:
                price = price_cache[cache_key]
            elif asset['type'] == 'Crypto':
                price = fetch_crypto_historical_price(asset['symbol'], date_str)
                price_cache[cache_key] = price
                import time
                time.sleep(0.5)  # Rate limit for CoinGecko
            else:
                price = fetch_historical_price(asset['symbol'], date_str)
                price_cache[cache_key] = price

            if price is not None:
                last_known_prices[asset['symbol']] = price
            else:
                # Use last known price (forward-fill for weekends/holidays)
                price = last_known_prices.get(asset['symbol'])

            if price is not None:
                value = asset['amount'] * price
                if asset['type'] == 'ETF':
                    etf_value += value
                elif asset['type'] == 'Crypto':
                    crypto_value += value
                elif asset['type'] == 'Commodity':
                    commodity_value += value
                elif asset['type'] == 'Stock':
                    stock_value += value

        total_value = etf_value + crypto_value + commodity_value + stock_value

        if total_value > 0:
            # Check by date only (UNIQUE constraint is on date, not date+user_id)
            c.execute('SELECT id FROM portfolio_history WHERE date = ?', (date_str,))
            existing = c.fetchone()
            if existing:
                c.execute('''UPDATE portfolio_history
                             SET total_value=?, etf_value=?, crypto_value=?, commodity_value=?, stock_value=?, user_id=?
                             WHERE id=?''',
                          (total_value, etf_value, crypto_value, commodity_value, stock_value, user_id or DEFAULT_TEST_USER_ID, existing[0]))
            else:
                c.execute('''INSERT INTO portfolio_history
                             (date, total_value, etf_value, crypto_value, commodity_value, stock_value, user_id)
                             VALUES (?, ?, ?, ?, ?, ?, ?)''',
                          (date_str, total_value, etf_value, crypto_value, commodity_value, stock_value, user_id or DEFAULT_TEST_USER_ID))
            backfilled += 1
            print(f"  [OK] {date_str}: Total \u20ac{total_value:.2f} (ETF: \u20ac{etf_value:.2f}, Crypto: \u20ac{crypto_value:.2f}, Commodity: \u20ac{commodity_value:.2f}, Stock: \u20ac{stock_value:.2f})")

        conn.commit()

    conn.close()
    print(f"[BACKFILL] Done! Backfilled {backfilled} days")
    return {'success': True, 'backfilled': backfilled}

# Bitvavo API Integration
def sync_bitvavo():
    """Sync crypto portfolio from Bitvavo API"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    c.execute('SELECT api_key, api_secret, is_connected, user_id FROM api_connections WHERE platform = ?', ('bitvavo',))
    result = c.fetchone()

    if not result or not result[0] or not result[1] or result[2] == 0:
        conn.close()
        return {'success': False, 'error': 'Bitvavo not connected'}

    api_key = result[0]
    api_secret = result[1]
    user_id = result[3]
    
    try:
        import hmac
        import hashlib
        
        print("  [SYNC] Fetching Bitvavo portfolio...")
        
        timestamp = str(int(time.time() * 1000))
        method = 'GET'
        endpoint = '/v2/balance'
        
        signature_string = timestamp + method + endpoint
        signature = hmac.new(
            api_secret.encode('utf-8'),
            signature_string.encode('utf-8'),
            hashlib.sha256
        ).hexdigest()
        
        url = f'https://api.bitvavo.com{endpoint}'
        req = urllib.request.Request(url)
        req.add_header('Bitvavo-Access-Key', api_key)
        req.add_header('Bitvavo-Access-Signature', signature)
        req.add_header('Bitvavo-Access-Timestamp', timestamp)
        
        with urllib.request.urlopen(req, timeout=10) as response:
            balances = json.loads(response.read().decode())
        
        c.execute("DELETE FROM assets WHERE source = 'bitvavo'")
        
        synced = 0
        for balance in balances:
            symbol = balance.get('symbol')
            available = float(balance.get('available', 0))
            
            if available > 0 and symbol != 'EUR':
                try:
                    price_url = f'https://api.bitvavo.com/v2/ticker/price?market={symbol}-EUR'
                    price_req = urllib.request.Request(price_url)
                    
                    with urllib.request.urlopen(price_req, timeout=5) as price_response:
                        price_data = json.loads(price_response.read().decode())
                        price_eur = float(price_data.get('price', 0))
                    
                    if price_eur > 0:
                        value = available * price_eur
                        
                        crypto_names = {
                            'BTC': 'Bitcoin',
                            'ETH': 'Ethereum',
                            'ADA': 'Cardano',
                            'DOT': 'Polkadot',
                            'SOL': 'Solana'
                        }
                        name = crypto_names.get(symbol, symbol)

                        # Get sector and geography for charts
                        sector, geography = auto_detect_sector_geography(symbol, 'Crypto')

                        c.execute('''INSERT INTO assets
                                     (name, symbol, type, amount, value, purchase_price, notes, last_updated, source, user_id, sector, geography)
                                     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                                  (name, symbol, 'Crypto', available, value, 0,
                                   'Bitvavo', datetime.now().isoformat(), 'bitvavo', user_id, sector, geography))
                        synced += 1
                        print(f"    [OK] Synced {symbol}: {available} = EUR{value:.2f}")
                        
                        time.sleep(0.3)
                        
                except Exception as e:
                    print(f"    [WARNING] Could not fetch price for {symbol}: {e}")
                    continue
        
        c.execute('UPDATE api_connections SET last_sync = ? WHERE platform = ?',
                 (datetime.now().isoformat(), 'bitvavo'))
        
        conn.commit()
        conn.close()
        
        print(f"  [SUCCESS] Bitvavo: Synced {synced} positions")
        return {'success': True, 'synced': synced}
        
    except Exception as e:
        conn.close()
        error_msg = f"Error: {str(e)}"
        print(f"  [ERROR] {error_msg}")
        return {'success': False, 'error': error_msg}

# API Connection Management
def get_api_connections():
    """Get all API connection statuses"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()
    c.execute('SELECT platform, is_connected, last_sync FROM api_connections')
    connections = {}
    for row in c.fetchall():
        connections[row[0]] = {
            'connected': bool(row[1]),
            'last_sync': row[2]
        }
    conn.close()
    return connections

def save_api_connection(platform, api_key, api_secret=None):
    """Save API credentials"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()
    
    if api_secret:
        c.execute('''UPDATE api_connections 
                     SET api_key = ?, api_secret = ?, is_connected = 1 
                     WHERE platform = ?''',
                  (api_key, api_secret, platform))
    else:
        c.execute('''UPDATE api_connections 
                     SET api_key = ?, is_connected = 1 
                     WHERE platform = ?''',
                  (api_key, platform))
    
    conn.commit()
    conn.close()

def disconnect_api(platform):
    """Disconnect API and remove credentials"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()
    
    c.execute('DELETE FROM assets WHERE source = ?', (platform,))
    
    c.execute('''UPDATE api_connections 
                 SET api_key = NULL, api_secret = NULL, is_connected = 0, last_sync = NULL 
                 WHERE platform = ?''',
              (platform,))
    
    conn.commit()
    conn.close()

def test_api_connection(platform, api_key, api_secret=None):
    """Test API credentials before saving"""
    import base64

    try:
        if platform == 'trading212':
            # Trading 212 uses Basic authentication with api_key:api_secret
            credentials = f"{api_key}:{api_secret or ''}"
            encoded_credentials = base64.b64encode(credentials.encode()).decode()

            url = 'https://live.trading212.com/api/v0/equity/account/cash'
            req = urllib.request.Request(url)
            req.add_header('Authorization', f'Basic {encoded_credentials}')
            req.add_header('User-Agent', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')
            req.add_header('Accept', 'application/json')

            with urllib.request.urlopen(req, timeout=10) as response:
                data = json.loads(response.read().decode())
                return {'success': True, 'message': 'Connection successful!'}
                
        elif platform == 'bitvavo':
            import hmac
            import hashlib
            
            timestamp = str(int(time.time() * 1000))
            method = 'GET'
            endpoint = '/v2/account'
            
            signature_string = timestamp + method + endpoint
            signature = hmac.new(
                api_secret.encode('utf-8'),
                signature_string.encode('utf-8'),
                hashlib.sha256
            ).hexdigest()
            
            url = f'https://api.bitvavo.com{endpoint}'
            req = urllib.request.Request(url)
            req.add_header('Bitvavo-Access-Key', api_key)
            req.add_header('Bitvavo-Access-Signature', signature)
            req.add_header('Bitvavo-Access-Timestamp', timestamp)
            
            with urllib.request.urlopen(req, timeout=10) as response:
                data = json.loads(response.read().decode())
                return {'success': True, 'message': 'Connection successful!'}
        
        return {'success': False, 'error': 'Unknown platform'}

    except urllib.error.HTTPError as e:
        # Read the error response body for more details
        try:
            error_body = e.read().decode('utf-8')
            print(f"API test error {e.code}: {error_body}")
            return {'success': False, 'error': f'API Error: {e.code} - {error_body if error_body else "Invalid credentials"}'}
        except:
            return {'success': False, 'error': f'API Error: {e.code} - Invalid credentials'}
    except Exception as e:
        print(f"Connection test exception: {str(e)}")
        return {'success': False, 'error': f'Connection failed: {str(e)}'}

def update_stock_prices():
    """Update all stock and ETF prices"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()
    c.execute("SELECT id, symbol, amount FROM assets WHERE type IN ('Stock', 'ETF')")
    stock_assets = c.fetchall()

    updated = 0
    for asset_id, symbol, amount in stock_assets:
        price_per_unit = fetch_stock_price(symbol)
        if price_per_unit:
            new_value = price_per_unit * amount
            c.execute('UPDATE assets SET value = ?, last_updated = ? WHERE id = ?',
                     (new_value, datetime.now().isoformat(), asset_id))

            # Save price history
            c.execute('''INSERT INTO asset_price_history (asset_id, symbol, price, date)
                         VALUES (?, ?, ?, ?)''',
                     (asset_id, symbol, price_per_unit, datetime.now().isoformat()))

            # Check price alerts
            check_price_alerts(c, asset_id, symbol, price_per_unit)

            updated += 1
            print(f"  → Updated {symbol}: €{new_value:.2f}")
        time.sleep(0.5)

    conn.commit()
    conn.close()
    return updated

def fetch_physical_metal_price(metal_type):
    """Fetch spot price per gram for physical metals in EUR"""
    try:
        # Using metals.live API (free, real-time spot prices)
        url = 'https://api.metals.live/v1/spot'
        req = urllib.request.Request(url)
        req.add_header('User-Agent', 'Mozilla/5.0')

        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode())

            # API returns prices per troy ounce in USD
            # Convert to EUR per gram (1 troy oz = 31.1035 grams)
            usd_to_eur = 0.92  # Approximate EUR/USD rate

            metal_map = {
                'GOLD': 0,
                'SILVER': 1,
                'PLATINUM': 2,
                'PALLADIUM': 3
            }

            if metal_type in metal_map:
                price_usd_per_oz = data[metal_map[metal_type]]['price']
                price_eur_per_gram = (price_usd_per_oz * usd_to_eur) / 31.1035
                return price_eur_per_gram

        return None
    except Exception as e:
        print(f"  [ERROR] Error fetching {metal_type} price: {e}")
        return None


def update_commodity_prices():
    """Update commodity prices (gold/silver ETCs and physical metals)"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()
    c.execute("SELECT id, symbol, amount, type FROM assets WHERE type IN ('Commodity', 'Physical Metal')")
    commodity_assets = c.fetchall()

    updated = 0
    for asset_id, symbol, amount, asset_type in commodity_assets:
        if asset_type == 'Physical Metal':
            # For physical metals, fetch spot price per gram
            price_per_gram = fetch_physical_metal_price(symbol)
            if price_per_gram:
                # Amount is stored in grams
                new_value = price_per_gram * amount
                c.execute('UPDATE assets SET value = ?, last_updated = ? WHERE id = ?',
                         (new_value, datetime.now().isoformat(), asset_id))

                # Save price history (price per gram)
                c.execute('''INSERT INTO asset_price_history (asset_id, symbol, price, date)
                             VALUES (?, ?, ?, ?)''',
                         (asset_id, symbol, price_per_gram, datetime.now().isoformat()))

                updated += 1
                print(f"  → Updated {symbol} ({amount:.2f}g): €{new_value:.2f}")
        else:
            # Regular commodity ETC/ETF
            price_per_unit = fetch_commodity_price(symbol)
            if price_per_unit:
                new_value = price_per_unit * amount
                c.execute('UPDATE assets SET value = ?, last_updated = ? WHERE id = ?',
                         (new_value, datetime.now().isoformat(), asset_id))

                # Save price history
                c.execute('''INSERT INTO asset_price_history (asset_id, symbol, price, date)
                             VALUES (?, ?, ?, ?)''',
                         (asset_id, symbol, price_per_unit, datetime.now().isoformat()))

                # Check price alerts
                check_price_alerts(c, asset_id, symbol, price_per_unit)

                updated += 1
                print(f"  → Updated {symbol}: €{new_value:.2f}")
        time.sleep(0.5)

    conn.commit()
    conn.close()
    return updated

def update_all_prices():
    """Update all asset prices (stocks, crypto, commodities)"""
    print("\n[UPDATE] Updating all prices...")
    results = {
        'crypto': update_crypto_prices(),
        'stocks': update_stock_prices(),
        'commodities': update_commodity_prices()
    }
    save_portfolio_snapshot()
    print(f"\n[SUCCESS] Updated {sum(results.values())} assets total")
    return results

def save_portfolio_snapshot(user_id=None):
    """Save daily portfolio snapshot for a user"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    if user_id:
        c.execute('SELECT type, SUM(value) FROM assets WHERE user_id = ? GROUP BY type', (user_id,))
    else:
        c.execute('SELECT type, SUM(value) FROM assets GROUP BY type')
    totals = {row[0]: row[1] for row in c.fetchall()}

    total_value = sum(totals.values())
    etf_value = totals.get('ETF', 0)
    crypto_value = totals.get('Crypto', 0)
    commodity_value = totals.get('Commodity', 0)
    stock_value = totals.get('Stock', 0)

    today = datetime.now().strftime('%Y-%m-%d')

    if user_id:
        c.execute('''
            INSERT OR REPLACE INTO portfolio_history
            (date, total_value, etf_value, crypto_value, commodity_value, stock_value, user_id)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (today, total_value, etf_value, crypto_value, commodity_value, stock_value, user_id))
    else:
        c.execute('''
            INSERT OR REPLACE INTO portfolio_history
            (date, total_value, etf_value, crypto_value, commodity_value, stock_value)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (today, total_value, etf_value, crypto_value, commodity_value, stock_value))

    conn.commit()
    conn.close()

def get_portfolio_history(days=30, user_id=None):
    """Get portfolio history for a user"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    start_date = (datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d')
    if user_id:
        c.execute('''
            SELECT date, total_value, etf_value, crypto_value, commodity_value, stock_value
            FROM portfolio_history
            WHERE date >= ? AND user_id = ?
            ORDER BY date ASC
        ''', (start_date, user_id))
    else:
        c.execute('''
            SELECT date, total_value, etf_value, crypto_value, commodity_value, stock_value
            FROM portfolio_history
            WHERE date >= ?
            ORDER BY date ASC
        ''', (start_date,))

    history = []
    rows = c.fetchall()

    # Just return the actual data points - no zero padding
    # This gives cleaner charts that show real portfolio history
    for row in rows:
        history.append({
            'date': row[0],
            'total': row[1],
            'etf': row[2],
            'crypto': row[3],
            'commodity': row[4],
            'stock': row[5] if len(row) > 5 else 0
        })

    # Append current live portfolio values as the final "now" data point
    # This ensures charts always show the most up-to-date value
    today = datetime.now().strftime('%Y-%m-%d')
    assets = get_assets(user_id)
    if assets:
        etf_live = sum(a['value'] for a in assets if a['type'] == 'ETF')
        crypto_live = sum(a['value'] for a in assets if a['type'] == 'Crypto')
        commodity_live = sum(a['value'] for a in assets if a['type'] == 'Commodity')
        stock_live = sum(a['value'] for a in assets if a['type'] == 'Stock')
        total_live = etf_live + crypto_live + commodity_live + stock_live

        if total_live > 0:
            # Replace today's entry if it exists, or append as new
            if history and history[-1]['date'] == today:
                history[-1] = {
                    'date': today,
                    'total': total_live,
                    'etf': etf_live,
                    'crypto': crypto_live,
                    'commodity': commodity_live,
                    'stock': stock_live
                }
            else:
                history.append({
                    'date': today,
                    'total': total_live,
                    'etf': etf_live,
                    'crypto': crypto_live,
                    'commodity': commodity_live,
                    'stock': stock_live
                })

    conn.close()
    return history

def get_asset_price_history(asset_id, days=30):
    """Get price history for a specific asset. Falls back to Yahoo Finance / CoinGecko if no stored data."""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    start_date = (datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d')
    c.execute('''
        SELECT date, price
        FROM asset_price_history
        WHERE asset_id = ? AND date >= ?
        ORDER BY date ASC
    ''', (asset_id, start_date))

    history = [{'date': row[0][:10], 'price': row[1]} for row in c.fetchall()]

    # If insufficient stored data, fetch from Yahoo Finance / CoinGecko
    if len(history) < 5:
        c.execute('SELECT symbol, type FROM assets WHERE id = ?', (asset_id,))
        row = c.fetchone()
        if row:
            symbol, asset_type = row
            fetched = fetch_asset_price_history_online(symbol, asset_type, days)
            if fetched:
                history = fetched

    conn.close()
    return history


# Cache for resolved Yahoo Finance symbols (e.g. VWCE -> VWCE.AS)
_yahoo_symbol_cache = {}

def fetch_asset_price_history_online(symbol, asset_type, days=90):
    """Fetch historical prices from Yahoo Finance or CoinGecko"""
    if asset_type == 'Crypto':
        return _fetch_crypto_history(symbol, days)
    else:
        return _fetch_yahoo_history(symbol, days)


def _fetch_yahoo_history(symbol, days=90):
    """Fetch historical price data from Yahoo Finance"""
    # Check cache first
    if symbol in _yahoo_symbol_cache:
        result = _try_yahoo_fetch(_yahoo_symbol_cache[symbol], days)
        if result:
            return result

    # Try the symbol as-is first, then European exchanges (AS/DE most likely for NL)
    symbols_to_try = [symbol]
    if '.' not in symbol and not symbol.startswith('^'):
        symbols_to_try += [f"{symbol}.AS", f"{symbol}.DE", f"{symbol}.L", f"{symbol}.PA", f"{symbol}.MI"]

    for try_symbol in symbols_to_try:
        result = _try_yahoo_fetch(try_symbol, days)
        if result:
            _yahoo_symbol_cache[symbol] = try_symbol
            return result

    print(f"  [HISTORY] Could not fetch Yahoo history for {symbol}")
    return []


def _try_yahoo_fetch(symbol, days=90):
    """Try fetching history for a single Yahoo Finance symbol"""
    try:
        end = int(datetime.now().timestamp())
        start = int((datetime.now() - timedelta(days=days)).timestamp())
        url = f'https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?period1={start}&period2={end}&interval=1d'
        req = urllib.request.Request(url)
        req.add_header('User-Agent', 'WealthSync/1.0')

        with urllib.request.urlopen(req, timeout=5) as response:
            data = json.loads(response.read().decode())
            result = data['chart']['result'][0]
            timestamps = result.get('timestamp', [])
            closes = result['indicators']['quote'][0].get('close', [])
            currency = result['meta'].get('currency', 'EUR')

            if not timestamps or len(timestamps) < 2:
                return None

            # Get exchange rate once for the entire dataset
            eur_rate = 1.0
            if currency != 'EUR':
                eur_rate = _get_eur_rate(currency)

            history = []
            for ts, price in zip(timestamps, closes):
                if price is None:
                    continue
                converted = price * eur_rate
                if converted:
                    date_str = datetime.fromtimestamp(ts).strftime('%Y-%m-%d')
                    history.append({'date': date_str, 'price': round(converted, 2)})

            # Deduplicate by date (keep last)
            seen = {}
            for h in history:
                seen[h['date']] = h
            result_list = sorted(seen.values(), key=lambda x: x['date'])

            if len(result_list) >= 2:
                return result_list
    except Exception:
        pass
    return None


# Cache for exchange rates
_eur_rate_cache = {}

def _get_eur_rate(currency):
    """Get EUR conversion rate with caching"""
    if currency in _eur_rate_cache:
        return _eur_rate_cache[currency]
    try:
        url = f'https://api.exchangerate-api.com/v4/latest/{currency}'
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=5) as response:
            data = json.loads(response.read().decode())
            rate = data['rates'].get('EUR', 1)
            _eur_rate_cache[currency] = rate
            return rate
    except:
        fallback = {'USD': 0.92, 'GBP': 1.17, 'JPY': 0.0062, 'CHF': 1.05}
        rate = fallback.get(currency, 1)
        _eur_rate_cache[currency] = rate
        return rate


def _fetch_crypto_history(symbol, days=90):
    """Fetch historical crypto prices from CoinGecko"""
    try:
        coin_map = {
            'BTC': 'bitcoin', 'ETH': 'ethereum', 'ADA': 'cardano',
            'DOT': 'polkadot', 'SOL': 'solana', 'XRP': 'ripple',
            'DOGE': 'dogecoin', 'MATIC': 'matic-network'
        }
        coin_id = coin_map.get(symbol.upper(), symbol.lower())
        url = f'https://api.coingecko.com/api/v3/coins/{coin_id}/market_chart?vs_currency=eur&days={days}'
        req = urllib.request.Request(url)
        req.add_header('User-Agent', 'WealthSync/1.0')

        with urllib.request.urlopen(req, timeout=15) as response:
            data = json.loads(response.read().decode())
            prices = data.get('prices', [])

            history = []
            seen = {}
            for ts, price in prices:
                date_str = datetime.fromtimestamp(ts / 1000).strftime('%Y-%m-%d')
                seen[date_str] = {'date': date_str, 'price': round(price, 2)}

            return sorted(seen.values(), key=lambda x: x['date'])
    except Exception as e:
        print(f"  [HISTORY] Error fetching CoinGecko history for {symbol}: {e}")
        return []

def add_price_alert(asset_id, symbol, target_price, condition, user_id=None):
    """Add a price alert for an asset"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    c.execute('''INSERT INTO price_alerts
                 (asset_id, symbol, target_price, condition, user_id)
                 VALUES (?, ?, ?, ?, ?)''',
              (asset_id, symbol, target_price, condition, user_id))

    conn.commit()
    conn.close()

def get_price_alerts(user_id=None):
    """Get all active price alerts for a user"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    if user_id:
        c.execute('''SELECT pa.id, a.name, pa.symbol, pa.target_price, pa.condition, pa.is_active
                     FROM price_alerts pa
                     JOIN assets a ON pa.asset_id = a.id
                     WHERE pa.user_id = ?
                     ORDER BY pa.created_at DESC''', (user_id,))
    else:
        c.execute('''SELECT pa.id, a.name, pa.symbol, pa.target_price, pa.condition, pa.is_active
                     FROM price_alerts pa
                     JOIN assets a ON pa.asset_id = a.id
                     ORDER BY pa.created_at DESC''')

    alerts = []
    for row in c.fetchall():
        alerts.append({
            'id': row[0],
            'name': row[1],
            'symbol': row[2],
            'target_price': row[3],
            'condition': row[4],
            'is_active': bool(row[5])
        })

    conn.close()
    return alerts

def delete_price_alert(alert_id):
    """Delete a price alert"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()
    c.execute('DELETE FROM price_alerts WHERE id = ?', (alert_id,))
    conn.commit()
    conn.close()

def calculate_rebalancing_suggestions(assets, summary):
    """Calculate rebalancing suggestions based on target allocations"""
    target_allocations = {
        'ETF': 80,
        'Crypto': 10,
        'Commodity': 10,
        'Stock': 0  # Can be adjusted
    }

    total_value = summary['total']
    suggestions = []

    for asset_type, target_percent in target_allocations.items():
        current_value = summary.get(asset_type.lower(), {}).get('value', 0)
        current_percent = (current_value / total_value * 100) if total_value > 0 else 0
        target_value = total_value * (target_percent / 100)
        difference = target_value - current_value

        if abs(difference) > (total_value * 0.02):  # Only suggest if >2% difference
            if difference > 0:
                suggestions.append({
                    'type': asset_type,
                    'action': 'buy',
                    'amount': difference,
                    'current_percent': current_percent,
                    'target_percent': target_percent
                })
            else:
                suggestions.append({
                    'type': asset_type,
                    'action': 'sell',
                    'amount': abs(difference),
                    'current_percent': current_percent,
                    'target_percent': target_percent
                })

    return suggestions

def get_assets(user_id=None):
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()
    if user_id:
        c.execute('SELECT id, name, symbol, type, amount, value, purchase_price, notes, last_updated, source FROM assets WHERE user_id = ?', (user_id,))
    else:
        # Legacy support: if no user_id, return all assets (for migration)
        c.execute('SELECT id, name, symbol, type, amount, value, purchase_price, notes, last_updated, source FROM assets')
    assets = []
    for row in c.fetchall():
        assets.append({
            'id': row[0],
            'name': row[1],
            'symbol': row[2],
            'type': row[3],
            'amount': row[4],
            'value': row[5],
            'purchase_price': row[6],
            'notes': row[7],
            'last_updated': row[8],
            'source': row[9]
        })
    conn.close()
    return assets

def add_asset(name, symbol, asset_type, amount, value, purchase_price, notes, user_id=None):
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()
    c.execute('''INSERT INTO assets
                 (name, symbol, type, amount, value, purchase_price, notes, last_updated, source, user_id)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
              (name, symbol, asset_type, amount, value, purchase_price, notes, datetime.now().isoformat(), 'manual', user_id))
    conn.commit()
    conn.close()

def update_asset(asset_id, name, symbol, asset_type, amount, value, purchase_price, notes, user_id=None):
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()
    if user_id:
        c.execute('''UPDATE assets
                     SET name=?, symbol=?, type=?, amount=?, value=?,
                         purchase_price=?, notes=?, last_updated=?
                     WHERE id=? AND user_id=?''',
                  (name, symbol, asset_type, amount, value, purchase_price, notes,
                   datetime.now().isoformat(), asset_id, user_id))
    else:
        c.execute('''UPDATE assets
                     SET name=?, symbol=?, type=?, amount=?, value=?,
                         purchase_price=?, notes=?, last_updated=?
                     WHERE id=?''',
                  (name, symbol, asset_type, amount, value, purchase_price, notes,
                   datetime.now().isoformat(), asset_id))
    conn.commit()
    conn.close()

def delete_asset(asset_id, user_id=None):
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()
    if user_id:
        c.execute('DELETE FROM assets WHERE id = ? AND user_id = ?', (asset_id, user_id))
    else:
        c.execute('DELETE FROM assets WHERE id = ?', (asset_id,))
    conn.commit()
    conn.close()

# Transaction Management Functions
def add_transaction(asset_id, trans_type, symbol, quantity, price_per_unit,
                   total_value, currency, fees, notes, transaction_date, user_id=None):
    """Add a transaction record"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()
    c.execute('''INSERT INTO transactions
                 (asset_id, type, symbol, quantity, price_per_unit, total_value,
                  currency, fees, notes, transaction_date, user_id)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
              (asset_id, trans_type, symbol, quantity, price_per_unit,
               total_value, currency, fees, notes, transaction_date, user_id))
    conn.commit()
    conn.close()

def get_transactions(asset_id=None, limit=None, user_id=None):
    """Get transaction history, optionally filtered by asset and user"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    if asset_id and user_id:
        query = '''SELECT t.*, a.name as asset_name
                   FROM transactions t
                   LEFT JOIN assets a ON t.asset_id = a.id
                   WHERE t.asset_id = ? AND t.user_id = ?
                   ORDER BY t.transaction_date DESC'''
        params = (asset_id, user_id)
    elif asset_id:
        query = '''SELECT t.*, a.name as asset_name
                   FROM transactions t
                   LEFT JOIN assets a ON t.asset_id = a.id
                   WHERE t.asset_id = ?
                   ORDER BY t.transaction_date DESC'''
        params = (asset_id,)
    elif user_id:
        query = '''SELECT t.*, a.name as asset_name
                   FROM transactions t
                   LEFT JOIN assets a ON t.asset_id = a.id
                   WHERE t.user_id = ?
                   ORDER BY t.transaction_date DESC'''
        params = (user_id,)
    else:
        query = '''SELECT t.*, a.name as asset_name
                   FROM transactions t
                   LEFT JOIN assets a ON t.asset_id = a.id
                   ORDER BY t.transaction_date DESC'''
        params = ()

    if limit:
        query += f' LIMIT {limit}'

    c.execute(query, params)
    transactions = []
    for row in c.fetchall():
        transactions.append({
            'id': row[0],
            'asset_id': row[1],
            'type': row[2],
            'symbol': row[3],
            'quantity': row[4],
            'price_per_unit': row[5],
            'total_value': row[6],
            'currency': row[7],
            'fees': row[8],
            'notes': row[9],
            'transaction_date': row[10],
            'created_at': row[11],
            'asset_name': row[12] if len(row) > 12 else None
        })
    conn.close()
    return transactions

def get_realized_gains(user_id=None):
    """Calculate realized gains/losses from sell transactions"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    # Get all sell transactions
    if user_id:
        c.execute('''
            SELECT t.id, t.symbol, t.quantity, t.price_per_unit, t.total_value,
                   t.fees, t.transaction_date, a.name as asset_name
            FROM transactions t
            LEFT JOIN assets a ON t.asset_id = a.id
            WHERE t.type = 'sell' AND t.user_id = ?
            ORDER BY t.transaction_date DESC
        ''', (user_id,))
    else:
        c.execute('''
            SELECT t.id, t.symbol, t.quantity, t.price_per_unit, t.total_value,
                   t.fees, t.transaction_date, a.name as asset_name
            FROM transactions t
            LEFT JOIN assets a ON t.asset_id = a.id
            WHERE t.type = 'sell'
            ORDER BY t.transaction_date DESC
        ''')

    sell_transactions = c.fetchall()
    realized_gains = []
    total_gain = 0
    total_sold = 0

    for sell in sell_transactions:
        sell_id, symbol, sell_qty, sell_price, sell_total, sell_fees, sell_date, asset_name = sell
        sell_fees = sell_fees or 0

        # Get average purchase price from buy transactions for this symbol before the sell date
        if user_id:
            c.execute('''
                SELECT AVG(price_per_unit), SUM(quantity), SUM(fees)
                FROM transactions
                WHERE symbol = ? AND type = 'buy' AND transaction_date <= ? AND user_id = ?
            ''', (symbol, sell_date, user_id))
        else:
            c.execute('''
                SELECT AVG(price_per_unit), SUM(quantity), SUM(fees)
                FROM transactions
                WHERE symbol = ? AND type = 'buy' AND transaction_date <= ?
            ''', (symbol, sell_date))

        buy_data = c.fetchone()
        avg_buy_price = buy_data[0] if buy_data and buy_data[0] else 0

        # Calculate gain/loss
        # Gain = (Sell Price - Avg Buy Price) * Quantity - Fees
        cost_basis = avg_buy_price * sell_qty
        proceeds = sell_total - sell_fees
        gain_loss = proceeds - cost_basis
        gain_percent = (gain_loss / cost_basis * 100) if cost_basis > 0 else 0

        realized_gains.append({
            'id': sell_id,
            'symbol': symbol,
            'asset_name': asset_name or symbol,
            'quantity': sell_qty,
            'sell_price': sell_price,
            'avg_buy_price': avg_buy_price,
            'proceeds': proceeds,
            'cost_basis': cost_basis,
            'gain_loss': gain_loss,
            'gain_percent': gain_percent,
            'fees': sell_fees,
            'date': sell_date
        })

        total_gain += gain_loss
        total_sold += proceeds

    conn.close()

    return {
        'transactions': realized_gains,
        'summary': {
            'total_gain': total_gain,
            'total_sold': total_sold,
            'num_sales': len(realized_gains)
        }
    }

def calculate_asset_performance(asset_id):
    """Calculate ROI and performance metrics for a specific asset"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    # Get current asset info
    c.execute('SELECT value, purchase_price, amount FROM assets WHERE id = ?', (asset_id,))
    asset = c.fetchone()
    if not asset:
        conn.close()
        return None

    current_value, purchase_price, quantity = asset

    # Get buy transactions for cost basis
    c.execute('''SELECT SUM(total_value + fees), SUM(quantity)
                 FROM transactions
                 WHERE asset_id = ? AND type = 'buy' ''', (asset_id,))
    buy_data = c.fetchone()

    # Get sell transactions
    c.execute('''SELECT SUM(total_value), SUM(quantity)
                 FROM transactions
                 WHERE asset_id = ? AND type = 'sell' ''', (asset_id,))
    sell_data = c.fetchone()

    # Ensure we have valid numeric values - handle all None cases
    total_invested = 0
    if buy_data and buy_data[0] is not None:
        total_invested = buy_data[0]
    elif purchase_price is not None:
        total_invested = purchase_price

    total_sold = 0
    if sell_data and sell_data[0] is not None:
        total_sold = sell_data[0]

    sold_quantity = 0
    if sell_data and sell_data[1] is not None:
        sold_quantity = sell_data[1]

    realized_gain = total_sold - (total_invested * (sold_quantity / quantity) if quantity > 0 and total_invested > 0 else 0)
    unrealized_gain = current_value - (total_invested - total_sold) if total_invested > 0 else current_value
    total_gain = realized_gain + unrealized_gain
    roi_percent = (total_gain / total_invested * 100) if total_invested > 0 else 0

    conn.close()

    return {
        'current_value': current_value,
        'total_invested': total_invested,
        'total_sold': total_sold,
        'realized_gain': realized_gain,
        'unrealized_gain': unrealized_gain,
        'total_gain': total_gain,
        'roi_percent': roi_percent
    }

# Goal Management Functions
def add_goal(name, target_amount, target_date=None, user_id=None):
    """Create a new financial goal"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()
    c.execute('''INSERT INTO goals (name, target_amount, target_date, user_id)
                 VALUES (?, ?, ?, ?)''', (name, target_amount, target_date, user_id))
    conn.commit()
    conn.close()

def get_goals(user_id=None):
    """Get all active goals with progress calculation for a user"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    # Get current total portfolio value for this user
    if user_id:
        c.execute('SELECT SUM(value) FROM assets WHERE user_id = ?', (user_id,))
    else:
        c.execute('SELECT SUM(value) FROM assets')
    total_value = c.fetchone()[0] or 0

    if user_id:
        c.execute('''SELECT id, name, target_amount, current_amount, target_date,
                            status, created_at, completed_at
                     FROM goals
                     WHERE status = 'active' AND user_id = ?
                     ORDER BY target_date ASC, created_at DESC''', (user_id,))
    else:
        c.execute('''SELECT id, name, target_amount, current_amount, target_date,
                            status, created_at, completed_at
                     FROM goals
                     WHERE status = 'active'
                     ORDER BY target_date ASC, created_at DESC''')

    goals = []
    for row in c.fetchall():
        # Use portfolio total as current amount for net worth goals
        current = total_value
        target = row[2]
        progress = (current / target * 100) if target > 0 else 0

        goals.append({
            'id': row[0],
            'name': row[1],
            'target_amount': target,
            'current_amount': current,
            'target_date': row[4],
            'status': row[5],
            'progress_percent': progress,
            'created_at': row[6]
        })

    conn.close()
    return goals

def update_goal(goal_id, name=None, target_amount=None, target_date=None, status=None, user_id=None):
    """Update a goal"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    updates = []
    params = []

    if name:
        updates.append('name = ?')
        params.append(name)
    if target_amount:
        updates.append('target_amount = ?')
        params.append(target_amount)
    if target_date:
        updates.append('target_date = ?')
        params.append(target_date)
    if status:
        updates.append('status = ?')
        params.append(status)
        if status == 'completed':
            updates.append('completed_at = ?')
            params.append(datetime.now().isoformat())

    params.append(goal_id)

    if updates:
        if user_id:
            c.execute(f"UPDATE goals SET {', '.join(updates)} WHERE id = ? AND user_id = ?", params + [user_id])
        else:
            c.execute(f"UPDATE goals SET {', '.join(updates)} WHERE id = ?", params)
        conn.commit()
    conn.close()

def delete_goal(goal_id):
    """Delete a goal"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()
    c.execute('DELETE FROM goals WHERE id = ?', (goal_id,))
    conn.commit()
    conn.close()

# Retirement Calculator Functions
def calculate_retirement(current_age, retirement_age, current_savings,
                        monthly_contribution, expected_return):
    """Calculate projected retirement savings"""
    years_to_retirement = retirement_age - current_age
    months_to_retirement = years_to_retirement * 12
    monthly_rate = expected_return / 12

    # Future value with contributions
    # FV = PV(1+r)^n + PMT * [((1+r)^n - 1) / r]
    future_value_current = current_savings * ((1 + monthly_rate) ** months_to_retirement)

    if monthly_rate > 0:
        future_value_contributions = monthly_contribution * (
            ((1 + monthly_rate) ** months_to_retirement - 1) / monthly_rate
        )
    else:
        future_value_contributions = monthly_contribution * months_to_retirement

    total_projected = future_value_current + future_value_contributions

    return {
        'projected_savings': total_projected,
        'years_to_retirement': years_to_retirement,
        'total_contributions': monthly_contribution * months_to_retirement,
        'growth_from_current': future_value_current - current_savings,
        'growth_from_contributions': future_value_contributions - (monthly_contribution * months_to_retirement)
    }

def calculate_required_contribution(current_age, target_age, current_savings,
                                    target_amount, expected_return):
    """Calculate required monthly contribution to reach a target amount"""
    years_to_target = target_age - current_age
    months_to_target = years_to_target * 12
    monthly_rate = expected_return / 12

    # Future value of current savings
    # FV_current = PV * (1 + r)^n
    future_value_current = current_savings * ((1 + monthly_rate) ** months_to_target)

    # Amount that needs to come from contributions
    amount_from_contributions = target_amount - future_value_current

    if amount_from_contributions <= 0:
        # Current savings alone will exceed target
        return {
            'required_monthly': 0,
            'years_to_target': years_to_target,
            'target_amount': target_amount,
            'future_value_current': future_value_current,
            'amount_from_contributions': 0,
            'total_contributions': 0,
            'growth_from_contributions': 0
        }

    # Solve for PMT: FV = PMT * [((1+r)^n - 1) / r]
    # PMT = FV / [((1+r)^n - 1) / r]
    # PMT = FV * r / ((1+r)^n - 1)
    if monthly_rate > 0:
        required_monthly = amount_from_contributions * monthly_rate / (
            ((1 + monthly_rate) ** months_to_target) - 1
        )
    else:
        # No growth, simple division
        required_monthly = amount_from_contributions / months_to_target

    total_contributions = required_monthly * months_to_target
    growth_from_contributions = amount_from_contributions - total_contributions

    return {
        'required_monthly': required_monthly,
        'years_to_target': years_to_target,
        'target_amount': target_amount,
        'future_value_current': future_value_current,
        'amount_from_contributions': amount_from_contributions,
        'total_contributions': total_contributions,
        'growth_from_contributions': growth_from_contributions
    }

def save_retirement_scenario(name, current_age, retirement_age, current_savings,
                             monthly_contribution, expected_return):
    """Save a retirement calculation scenario"""
    result = calculate_retirement(current_age, retirement_age, current_savings,
                                  monthly_contribution, expected_return)

    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()
    c.execute('''INSERT INTO retirement_scenarios
                 (name, current_age, retirement_age, current_savings,
                  monthly_contribution, expected_return_rate, projected_savings,
                  last_calculated)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
              (name, current_age, retirement_age, current_savings,
               monthly_contribution, expected_return, result['projected_savings'],
               datetime.now().isoformat()))
    conn.commit()
    conn.close()

    return result

# Correlation Analysis Function
def calculate_correlation_matrix():
    """Calculate correlation between assets based on price history"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    # Get all assets with price history
    c.execute('''SELECT DISTINCT symbol FROM asset_price_history''')
    symbols = [row[0] for row in c.fetchall()]

    if len(symbols) < 2:
        conn.close()
        return []

    correlations = []

    for i, symbol1 in enumerate(symbols):
        for symbol2 in symbols[i+1:]:
            # Get aligned price data for both symbols
            c.execute('''
                SELECT
                    a.price as price1,
                    b.price as price2
                FROM asset_price_history a
                JOIN asset_price_history b ON DATE(a.date) = DATE(b.date)
                WHERE a.symbol = ? AND b.symbol = ?
                ORDER BY a.date
            ''', (symbol1, symbol2))

            prices = c.fetchall()

            if len(prices) < 5:  # Need at least 5 data points
                continue

            # Calculate correlation coefficient (Pearson)
            prices1 = [p[0] for p in prices]
            prices2 = [p[1] for p in prices]

            n = len(prices1)
            sum1 = sum(prices1)
            sum2 = sum(prices2)
            sum1_sq = sum(p**2 for p in prices1)
            sum2_sq = sum(p**2 for p in prices2)
            sum_products = sum(p1 * p2 for p1, p2 in zip(prices1, prices2))

            numerator = n * sum_products - sum1 * sum2
            denominator_sq = (n * sum1_sq - sum1**2) * (n * sum2_sq - sum2**2)

            # Avoid complex numbers from negative sqrt
            if denominator_sq > 0:
                denominator = denominator_sq ** 0.5
                correlation = numerator / denominator
                correlations.append({
                    'asset1': symbol1,
                    'asset2': symbol2,
                    'correlation': correlation,
                    'strength': 'Strong' if abs(correlation) > 0.7 else 'Moderate' if abs(correlation) > 0.4 else 'Weak',
                    'direction': 'Positive' if correlation > 0 else 'Negative'
                })

    conn.close()
    return sorted(correlations, key=lambda x: abs(x['correlation']), reverse=True)

# Broker Integration Functions
def get_broker_list():
    """Return list of available brokers with metadata"""
    return [
        {'id': 'trading212', 'name': 'Trading 212', 'fields': ['api_key', 'api_secret'], 'enabled': True},
        {'id': 'bitvavo', 'name': 'Bitvavo', 'fields': ['api_key', 'api_secret'], 'enabled': True},
    ]

def calculate_summary(assets):
    total = sum(a['value'] for a in assets)
    total_cost = sum(a['purchase_price'] or 0 for a in assets)
    etf_total = sum(a['value'] for a in assets if a['type'] == 'ETF')
    crypto_total = sum(a['value'] for a in assets if a['type'] == 'Crypto')
    commodity_total = sum(a['value'] for a in assets if a['type'] == 'Commodity')
    stock_total = sum(a['value'] for a in assets if a['type'] == 'Stock')

    etf_percent = (etf_total / total * 100) if total > 0 else 0
    crypto_percent = (crypto_total / total * 100) if total > 0 else 0
    commodity_percent = (commodity_total / total * 100) if total > 0 else 0
    stock_percent = (stock_total / total * 100) if total > 0 else 0

    total_gain = total - total_cost if total_cost > 0 else 0
    total_gain_percent = (total_gain / total_cost * 100) if total_cost > 0 else 0

    # Get portfolio start date for annualized return calculation
    conn = sqlite3.connect(get_db_path())
    c2 = conn.cursor()
    c2.execute('SELECT MIN(date) FROM portfolio_history WHERE total_value > 0')
    row = c2.fetchone()
    portfolio_start_date = row[0] if row and row[0] else None
    conn.close()

    alerts = []
    if etf_percent < 70 or etf_percent > 90:
        alerts.append(f"ETFs at {etf_percent:.1f}% (target 80%)")
    if crypto_percent < 3 or crypto_percent > 17:
        alerts.append(f"Crypto at {crypto_percent:.1f}% (target 10%)")
    if commodity_percent < 3 or commodity_percent > 17:
        alerts.append(f"Commodities at {commodity_percent:.1f}% (target 10%)")

    gold = sum(a['value'] for a in assets if 'gold' in a['name'].lower())
    silver = sum(a['value'] for a in assets if 'silver' in a['name'].lower())
    if commodity_total > 0:
        gold_percent = (gold / commodity_total * 100)
        if gold_percent < 40 or gold_percent > 60:
            alerts.append(f"Gold/Silver: {gold_percent:.0f}/{100-gold_percent:.0f}% (target 50/50)")

    return {
        'total': total,
        'total_cost': total_cost,
        'total_gain': total_gain,
        'total_gain_percent': total_gain_percent,
        'portfolio_start_date': portfolio_start_date,
        'etf': {'value': etf_total, 'percent': etf_percent},
        'crypto': {'value': crypto_total, 'percent': crypto_percent},
        'commodity': {'value': commodity_total, 'percent': commodity_percent},
        'stock': {'value': stock_total, 'percent': stock_percent},
        'alerts': alerts
    }

# PHASE 1: Advanced Analytics Functions

def calculate_money_weighted_return(start_date=None, end_date=None):
    """
    Calculate Money-Weighted Return (MWR) - Internal Rate of Return (IRR)
    Shows how well YOU did with your timing of deposits/withdrawals
    """
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    # Get all cash flows (deposits, withdrawals)
    c.execute('''SELECT transaction_date, total_value, type
                 FROM transactions
                 WHERE type IN ('deposit', 'withdrawal')
                 ORDER BY transaction_date''')
    cash_flows = []
    for row in c.fetchall():
        date_obj = datetime.fromisoformat(row[0])
        amount = row[1] if row[2] == 'deposit' else -row[1]
        cash_flows.append((date_obj, amount))

    # Get current portfolio value
    c.execute('SELECT SUM(value) FROM assets')
    current_value = c.fetchone()[0] or 0

    conn.close()

    if not cash_flows:
        return {'mwr_percent': 0, 'method': 'No cash flows'}

    # Calculate IRR using Newton-Raphson method
    today = datetime.now()

    def npv(rate):
        """Net Present Value at given rate"""
        value = -current_value  # Final value (negative because it's outflow)
        for cf_date, cf_amount in cash_flows:
            years = (today - cf_date).days / 365.25
            value += cf_amount / ((1 + rate) ** years)
        return value

    # Newton-Raphson iteration to find IRR
    rate = 0.1  # Initial guess 10%
    for _ in range(100):  # Max iterations
        npv_value = npv(rate)
        if abs(npv_value) < 0.01:  # Converged
            break
        # Derivative approximation
        npv_plus = npv(rate + 0.0001)
        derivative = (npv_plus - npv_value) / 0.0001
        if abs(derivative) < 1e-10:
            break
        rate = rate - npv_value / derivative

    return {
        'mwr_percent': rate * 100,
        'annualized': True,
        'method': 'IRR'
    }


def calculate_time_weighted_return(start_date=None, end_date=None):
    """
    Calculate Time-Weighted Return (TWR) - Portfolio return independent of cash flows
    Shows how well the ASSETS performed
    """
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    # Get portfolio snapshots over time
    c.execute('''SELECT date, total_value, cash_flow
                 FROM portfolio_snapshots
                 ORDER BY date''')
    snapshots = c.fetchall()

    conn.close()

    if len(snapshots) < 2:
        return {'twr_percent': 0, 'method': 'Insufficient data', 'periods': 0}

    # Calculate holding period returns between cash flows
    cumulative_return = 1.0
    periods = 0

    for i in range(1, len(snapshots)):
        prev_value = snapshots[i-1][1]
        curr_value = snapshots[i][1]
        cash_flow = snapshots[i][2] or 0

        # Adjust current value for cash flow
        adjusted_value = curr_value - cash_flow

        if prev_value > 0:
            holding_return = adjusted_value / prev_value
            cumulative_return *= holding_return
            periods += 1

    twr = (cumulative_return - 1) * 100

    # Annualize if we have date range
    if snapshots:
        days = (datetime.fromisoformat(snapshots[-1][0]) -
                datetime.fromisoformat(snapshots[0][0])).days
        if days > 0:
            years = days / 365.25
            annualized_twr = (cumulative_return ** (1/years) - 1) * 100
        else:
            annualized_twr = twr
    else:
        annualized_twr = twr

    return {
        'twr_percent': twr,
        'annualized_twr_percent': annualized_twr,
        'periods': periods,
        'method': 'Geometric linking'
    }


def calculate_portfolio_risk_metrics(days=365, user_id=None):
    """
    Calculate comprehensive risk metrics:
    - Sharpe Ratio (return per unit of risk)
    - Beta (volatility vs market)
    - Volatility (standard deviation of returns)
    - Maximum Drawdown (worst peak-to-trough decline)
    - Value at Risk (VaR) at 95% confidence
    """
    import math
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    # Get portfolio history
    start_date = (datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d')
    if user_id:
        c.execute('''SELECT date, total_value
                     FROM portfolio_history
                     WHERE user_id = ? AND date >= ?
                     ORDER BY date ASC''', (user_id, start_date))
    else:
        c.execute('''SELECT date, total_value
                     FROM portfolio_history
                     WHERE date >= ?
                     ORDER BY date ASC''', (start_date,))
    history = c.fetchall()

    if len(history) < 30:
        conn.close()
        return {'error': 'Insufficient history (need 30+ days)'}

    # Calculate daily returns, filtering out artificial jumps from data gaps
    returns = []
    dates_used = []
    for i in range(1, len(history)):
        prev_date = datetime.fromisoformat(history[i-1][0])
        curr_date = datetime.fromisoformat(history[i][0])
        prev_value = history[i-1][1]
        curr_value = history[i][1]
        day_gap = (curr_date - prev_date).days

        if prev_value > 0 and day_gap <= 3:
            # Only use consecutive days (allow weekends = 3 day gap max)
            daily_return = (curr_value - prev_value) / prev_value
            returns.append(daily_return)
            dates_used.append(history[i][0])

    if len(returns) < 10:
        conn.close()
        return {'error': 'Insufficient consecutive data points'}

    # Volatility (annualized standard deviation)
    mean_return = sum(returns) / len(returns)
    variance = sum((r - mean_return) ** 2 for r in returns) / len(returns)
    volatility_daily = math.sqrt(variance)
    volatility_annual = volatility_daily * math.sqrt(252)  # 252 trading days

    # Sharpe Ratio (assume 2% risk-free rate)
    risk_free_rate = 0.02
    annual_return = mean_return * 252
    sharpe_ratio = (annual_return - risk_free_rate) / volatility_annual if volatility_annual > 0 else 0

    # Maximum Drawdown
    peak = history[0][1]
    max_drawdown = 0
    for date, value in history:
        if value > peak:
            peak = value
        drawdown = (peak - value) / peak if peak > 0 else 0
        if drawdown > max_drawdown:
            max_drawdown = drawdown

    # Value at Risk (95% confidence)
    sorted_returns = sorted(returns)
    var_index = int(len(sorted_returns) * 0.05)
    var_daily = abs(sorted_returns[var_index]) if var_index < len(sorted_returns) else 0
    current_value = history[-1][1]
    var_amount = current_value * var_daily

    # Beta (vs S&P 500) - match on dates for proper alignment
    portfolio_by_date = {row[0]: row[1] for row in history}

    c.execute('''SELECT date, price FROM benchmark_history
                 WHERE symbol = '^GSPC' AND date >= ?
                 ORDER BY date ASC''', (start_date,))
    benchmark_by_date = {row[0]: row[1] for row in c.fetchall()}

    # Find matching dates between portfolio and benchmark
    common_dates = sorted(set(portfolio_by_date.keys()) & set(benchmark_by_date.keys()))

    beta = 1.0  # Default
    if len(common_dates) >= 10:
        # Calculate aligned returns
        portfolio_returns = []
        benchmark_returns = []
        for i in range(1, len(common_dates)):
            prev_date = common_dates[i-1]
            curr_date = common_dates[i]

            prev_pf = portfolio_by_date[prev_date]
            curr_pf = portfolio_by_date[curr_date]
            prev_bm = benchmark_by_date[prev_date]
            curr_bm = benchmark_by_date[curr_date]

            # Skip gaps larger than 3 days
            day_gap = (datetime.fromisoformat(curr_date) - datetime.fromisoformat(prev_date)).days
            if prev_pf > 0 and prev_bm > 0 and day_gap <= 3:
                portfolio_returns.append((curr_pf - prev_pf) / prev_pf)
                benchmark_returns.append((curr_bm - prev_bm) / prev_bm)

        if len(portfolio_returns) >= 10:
            mean_pf = sum(portfolio_returns) / len(portfolio_returns)
            mean_bm = sum(benchmark_returns) / len(benchmark_returns)
            covariance = sum((portfolio_returns[i] - mean_pf) * (benchmark_returns[i] - mean_bm)
                           for i in range(len(portfolio_returns))) / len(portfolio_returns)
            bm_variance = sum((r - mean_bm) ** 2 for r in benchmark_returns) / len(benchmark_returns)
            beta = covariance / bm_variance if bm_variance > 0 else 1.0

    conn.close()

    return {
        'volatility_annual_percent': volatility_annual * 100,
        'sharpe_ratio': sharpe_ratio,
        'beta': beta,
        'max_drawdown_percent': max_drawdown * 100,
        'value_at_risk_daily_amount': var_amount,
        'value_at_risk_daily_percent': var_daily * 100,
        'risk_rating': get_risk_rating(volatility_annual, sharpe_ratio),
        'data_points': len(returns)
    }


def get_risk_rating(volatility, sharpe):
    """Convert metrics to human-readable risk rating"""
    if volatility < 0.10:
        vol_risk = 'Low'
    elif volatility < 0.20:
        vol_risk = 'Moderate'
    else:
        vol_risk = 'High'

    if sharpe > 1.5:
        sharpe_rating = 'Excellent'
    elif sharpe > 1.0:
        sharpe_rating = 'Good'
    elif sharpe > 0.5:
        sharpe_rating = 'Fair'
    else:
        sharpe_rating = 'Poor'

    return f"{vol_risk} volatility, {sharpe_rating} risk-adjusted return"


def add_dividend_payment(asset_id, symbol, amount_per_share, payment_date,
                        ex_date=None, total_amount=None, notes=None,
                        source_country='NL', withholding_tax_rate=0, withholding_tax_amount=0):
    """Record a dividend payment with Dutch tax tracking"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    # Get current quantity if total not provided
    if total_amount is None:
        c.execute('SELECT amount FROM assets WHERE id = ?', (asset_id,))
        quantity = c.fetchone()[0] or 0
        total_amount = amount_per_share * quantity

    # Calculate withholding tax if only rate provided
    if withholding_tax_rate > 0 and withholding_tax_amount == 0:
        withholding_tax_amount = total_amount * (withholding_tax_rate / 100)

    # Calculate net amount
    net_amount = total_amount - withholding_tax_amount

    c.execute('''INSERT INTO dividend_payments
                 (asset_id, symbol, amount_per_share, total_amount, payment_date,
                  ex_dividend_date, source_country, withholding_tax_rate,
                  withholding_tax_amount, net_amount, notes)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
              (asset_id, symbol, amount_per_share, total_amount, payment_date,
               ex_date, source_country, withholding_tax_rate,
               withholding_tax_amount, net_amount, notes))

    # Also record as transaction (use net amount)
    c.execute('''INSERT INTO transactions
                 (asset_id, type, symbol, total_value, transaction_date, notes)
                 VALUES (?, 'dividend', ?, ?, ?, ?)''',
              (asset_id, symbol, net_amount, payment_date, notes))

    conn.commit()
    conn.close()


def get_dividend_calendar(months_ahead=12):
    """Get upcoming dividend payments based on historical schedule"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    # Get assets with dividend history
    c.execute('''SELECT DISTINCT asset_id, symbol FROM dividend_payments''')
    dividend_assets = c.fetchall()

    calendar = []
    for asset_id, symbol in dividend_assets:
        # Get last 4 payments to detect frequency
        c.execute('''SELECT payment_date, amount_per_share
                     FROM dividend_payments
                     WHERE asset_id = ?
                     ORDER BY payment_date DESC LIMIT 4''', (asset_id,))
        payments = c.fetchall()

        if len(payments) >= 2:
            # Calculate average interval
            dates = [datetime.fromisoformat(p[0]) for p in payments]
            intervals = [(dates[i] - dates[i+1]).days for i in range(len(dates)-1)]
            avg_interval = sum(intervals) / len(intervals)

            # Project next payment
            last_date = dates[0]
            next_date = last_date + timedelta(days=avg_interval)
            last_amount = payments[0][1]

            # Get current quantity
            c.execute('SELECT amount, name FROM assets WHERE id = ?', (asset_id,))
            asset_data = c.fetchone()
            quantity = asset_data[0] or 0
            asset_name = asset_data[1]

            calendar.append({
                'asset_id': asset_id,
                'asset_name': asset_name,
                'symbol': symbol,
                'estimated_date': next_date.isoformat(),
                'estimated_amount': last_amount * quantity,
                'amount_per_share': last_amount,
                'quantity': quantity,
                'confidence': 'High' if len(payments) >= 4 else 'Medium'
            })

    conn.close()
    return sorted(calendar, key=lambda x: x['estimated_date'])


def calculate_dividend_metrics():
    """Calculate portfolio-wide dividend metrics"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    # Total dividend income (trailing 12 months)
    one_year_ago = (datetime.now() - timedelta(days=365)).isoformat()
    c.execute('''SELECT SUM(total_amount) FROM dividend_payments
                 WHERE payment_date >= ?''', (one_year_ago,))
    annual_income = c.fetchone()[0] or 0

    # Total portfolio value
    c.execute('SELECT SUM(value) FROM assets')
    portfolio_value = c.fetchone()[0] or 0

    # Portfolio yield
    portfolio_yield = (annual_income / portfolio_value * 100) if portfolio_value > 0 else 0

    # Monthly average
    monthly_avg = annual_income / 12

    # Dividend growth rate (compare last year to previous year)
    two_years_ago = (datetime.now() - timedelta(days=730)).isoformat()
    c.execute('''SELECT SUM(total_amount) FROM dividend_payments
                 WHERE payment_date >= ? AND payment_date < ?''',
              (two_years_ago, one_year_ago))
    previous_year = c.fetchone()[0] or 0

    growth_rate = ((annual_income - previous_year) / previous_year * 100) if previous_year > 0 else 0

    # Projected annual income based on current holdings
    c.execute('''SELECT a.id, a.amount, a.dividend_yield
                 FROM assets a
                 WHERE a.dividend_yield > 0''')
    projected_annual = 0
    for asset_id, quantity, div_yield in c.fetchall():
        c.execute('SELECT value FROM assets WHERE id = ?', (asset_id,))
        value = c.fetchone()[0] or 0
        projected_annual += value * (div_yield / 100)

    conn.close()

    return {
        'annual_income': annual_income,
        'monthly_average': monthly_avg,
        'portfolio_yield_percent': portfolio_yield,
        'growth_rate_percent': growth_rate,
        'projected_annual': projected_annual
    }


def get_etf_sector_breakdown(symbol):
    """
    Get sector breakdown for ETFs
    Data from ETF provider fact sheets (updated periodically)
    Returns dict of sector: percentage
    """
    # ETF sector compositions (approximate, based on latest fact sheets)
    etf_sectors = {
        # VWCE - Vanguard FTSE All-World (global diversified)
        'VWCE': {
            'Technology': 23.5,
            'Financials': 15.2,
            'Consumer Discretionary': 11.8,
            'Industrials': 10.5,
            'Healthcare': 10.3,
            'Consumer Staples': 7.1,
            'Energy': 4.8,
            'Materials': 4.2,
            'Real Estate': 3.5,
            'Communication Services': 5.8,
            'Utilities': 2.5,
            'Other': 0.8
        },
        # VGWE - Vanguard FTSE Emerging Markets (emerging markets)
        'VGWE': {
            'Technology': 20.5,
            'Financials': 22.8,
            'Consumer Discretionary': 14.2,
            'Communication Services': 10.5,
            'Materials': 8.5,
            'Energy': 6.2,
            'Industrials': 5.8,
            'Consumer Staples': 5.5,
            'Healthcare': 4.0,
            'Utilities': 2.0
        },
        # Add other diversified ETFs as needed
        'VTI': {
            'Technology': 29.5,
            'Financials': 13.0,
            'Healthcare': 13.5,
            'Consumer Discretionary': 10.5,
            'Industrials': 8.5,
            'Communication Services': 8.0,
            'Consumer Staples': 5.5,
            'Energy': 3.5,
            'Utilities': 2.5,
            'Real Estate': 2.5,
            'Materials': 2.0
        },
    }

    return etf_sectors.get(symbol, {})


def calculate_portfolio_allocation():
    """
    Calculate portfolio allocation by:
    - Asset type (Stock, ETF, Crypto, Commodity)
    - Sector (Technology, Healthcare, Finance, etc.) - expanded from ETF holdings
    - Geography (US, Europe, Asia, Global)
    """
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    # Get total value
    c.execute('SELECT SUM(value) FROM assets')
    total_value = c.fetchone()[0] or 0

    if total_value == 0:
        conn.close()
        return {'error': 'No assets'}

    # Allocation by type
    c.execute('''SELECT type, SUM(value) FROM assets GROUP BY type''')
    by_type = [{'type': row[0], 'value': row[1],
                'percent': row[1]/total_value*100} for row in c.fetchall()]

    # Allocation by sector - WITH ETF expansion
    c.execute('SELECT symbol, sector, value FROM assets')
    assets = c.fetchall()

    sector_totals = {}
    for symbol, sector, value in assets:
        if sector == 'Diversified':
            # Expand diversified ETF into underlying sectors
            etf_breakdown = get_etf_sector_breakdown(symbol)
            if etf_breakdown:
                for etf_sector, percentage in etf_breakdown.items():
                    sector_value = value * (percentage / 100)
                    sector_totals[etf_sector] = sector_totals.get(etf_sector, 0) + sector_value
            else:
                # No breakdown available, keep as Diversified
                sector_totals['Diversified'] = sector_totals.get('Diversified', 0) + value
        else:
            # Direct sector mapping
            sector_totals[sector] = sector_totals.get(sector, 0) + value

    by_sector = [{'sector': sector, 'value': value,
                  'percent': value/total_value*100}
                 for sector, value in sector_totals.items()]

    # Allocation by geography
    c.execute('''SELECT a.geography, SUM(a.value)
                 FROM assets a
                 WHERE a.geography IS NOT NULL
                 GROUP BY a.geography''')
    by_geography = [{'geography': row[0], 'value': row[1],
                     'percent': row[1]/total_value*100} for row in c.fetchall()]

    conn.close()

    # Calculate concentration risk (Herfindahl index)
    type_hhi = sum([(x['percent']/100)**2 for x in by_type])
    sector_hhi = sum([(x['percent']/100)**2 for x in by_sector]) if by_sector else 0

    concentration_rating = 'Highly Concentrated' if type_hhi > 0.5 else \
                          'Moderately Concentrated' if type_hhi > 0.25 else \
                          'Well Diversified'

    return {
        'by_type': sorted(by_type, key=lambda x: x['value'], reverse=True),
        'by_sector': sorted(by_sector, key=lambda x: x['value'], reverse=True),
        'by_geography': sorted(by_geography, key=lambda x: x['value'], reverse=True),
        'total_value': total_value,
        'concentration_rating': concentration_rating,
        'type_hhi': type_hhi,
        'sector_hhi': sector_hhi
    }


def auto_detect_sector_geography(symbol, asset_type):
    """
    Auto-detect sector and geography from symbol
    Maps to economic sectors where possible
    """
    # Sector mapping - use economic sectors for specialized ETFs, stocks
    sector_map = {
        # Individual Stocks
        'AAPL': ('Technology', 'US'), 'MSFT': ('Technology', 'US'),
        'GOOGL': ('Technology', 'US'), 'AMZN': ('Consumer Discretionary', 'US'),
        'TSLA': ('Consumer Discretionary', 'US'), 'NVDA': ('Technology', 'US'),

        # Crypto
        'BTC': ('Cryptocurrency', 'Global'), 'ETH': ('Cryptocurrency', 'Global'),

        # Sector-Specific ETFs (map to their sector)
        'XLKS': ('Technology', 'US'),           # Technology sector ETF
        'QUTM': ('Technology', 'US'),           # Quantum computing (tech)
        'NUKL': ('Energy', 'Global'),            # Nuclear energy
        'XLE': ('Energy', 'US'),                 # Energy sector ETF
        'XLF': ('Financials', 'US'),             # Financial sector ETF
        'XLV': ('Healthcare', 'US'),             # Healthcare sector ETF
        'XLI': ('Industrials', 'US'),            # Industrial sector ETF
        'XLP': ('Consumer Staples', 'US'),       # Consumer staples
        'XLY': ('Consumer Discretionary', 'US'), # Consumer discretionary
        'XLU': ('Utilities', 'US'),              # Utilities sector ETF
        'XLB': ('Materials', 'US'),              # Materials sector ETF
        'XLRE': ('Real Estate', 'US'),           # Real estate sector ETF

        # Diversified ETFs (broad market - leave as Diversified)
        'VWCE': ('Diversified', 'Global'),       # Global all-cap
        'VWRL': ('Diversified', 'Global'),       # Global all-cap
        'VTI': ('Diversified', 'US'),            # US total market
        'SPY': ('Diversified', 'US'),            # S&P 500
        'VOO': ('Diversified', 'US'),            # S&P 500
        'VGWE': ('Diversified', 'Emerging Markets'),  # Emerging markets
        'VWO': ('Diversified', 'Emerging Markets'),   # Emerging markets

        # Commodities
        'WGLD': ('Commodities', 'Global'), 'WSLV': ('Commodities', 'Global'),
        'GLD': ('Commodities', 'Global'), 'SLV': ('Commodities', 'Global'),
        'GDX': ('Commodities', 'Global'),  # Gold miners
        'GOLD': ('Commodities', 'Global'), 'SILVER': ('Commodities', 'Global'),
    }

    if symbol in sector_map:
        return sector_map[symbol]

    # Default based on type
    if asset_type == 'Crypto':
        return ('Cryptocurrency', 'Global')
    elif asset_type == 'Commodity':
        return ('Commodities', 'Global')
    elif asset_type == 'ETF':
        return ('Diversified', 'Global')
    elif asset_type == 'Stock':
        return ('Equities', 'Unknown')
    else:
        return ('Other', 'Unknown')


def populate_missing_sector_geography():
    """Populate sector and geography for assets that don't have this data"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    c.execute('SELECT id, symbol, type FROM assets WHERE sector IS NULL OR geography IS NULL')
    assets = c.fetchall()

    updated = 0
    for asset_id, symbol, asset_type in assets:
        sector, geography = auto_detect_sector_geography(symbol, asset_type)
        c.execute('UPDATE assets SET sector = ?, geography = ? WHERE id = ?',
                 (sector, geography, asset_id))
        updated += 1

    conn.commit()
    conn.close()

    print(f"[INFO] Updated sector/geography for {updated} assets")
    return updated


def compare_to_benchmark(benchmark_symbol='^GSPC', days=365, user_id=None):
    """Compare portfolio performance to a benchmark (default S&P 500)"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    # For short periods (1 day, 1 week), fetch more data to ensure we get at least 2 points
    # This handles weekends, holidays, and gaps from server downtime
    fetch_days = max(days, 10) if days <= 7 else days
    start_date = (datetime.now() - timedelta(days=fetch_days)).strftime('%Y-%m-%d')

    # Get portfolio history using date range instead of LIMIT
    if user_id:
        c.execute('''SELECT date, total_value
                     FROM portfolio_history
                     WHERE user_id = ? AND date >= ?
                     ORDER BY date ASC''', (user_id, start_date))
    else:
        c.execute('''SELECT date, total_value
                     FROM portfolio_history
                     WHERE date >= ?
                     ORDER BY date ASC''', (start_date,))
    portfolio_history = c.fetchall()

    # For short periods, only keep the last N+1 data points to compare correctly
    if days <= 7 and len(portfolio_history) > days + 1:
        portfolio_history = portfolio_history[-(days + 1):]

    # Get benchmark history - use only one price per date (prefer entries without timestamps)
    c.execute('''SELECT DATE(date) as day, price
                 FROM benchmark_history
                 WHERE symbol = ?
                 AND date NOT LIKE '%:%'
                 AND DATE(date) >= ?
                 GROUP BY DATE(date)
                 ORDER BY DATE(date) ASC''', (benchmark_symbol, start_date))
    benchmark_history = c.fetchall()

    # For short periods, only keep the last N+1 benchmark points
    if days <= 7 and len(benchmark_history) > days + 1:
        benchmark_history = benchmark_history[-(days + 1):]

    if len(portfolio_history) < 2:
        conn.close()
        return {'error': 'Insufficient portfolio data'}

    if len(benchmark_history) < 2:
        conn.close()
        return {
            'error': 'No historical benchmark data available yet. Benchmark data will be collected over time as the auto-sync runs.',
            'portfolio_return_percent': 0,
            'benchmark_return_percent': 0,
            'alpha_percent': 0,
            'benchmark_name': 'N/A',
            'days': 0
        }

    # Calculate returns - skip leading zeros in portfolio history
    portfolio_start = 0
    for date, value in portfolio_history:
        if value > 0:
            portfolio_start = value
            break

    portfolio_end = portfolio_history[-1][1]
    portfolio_return = ((portfolio_end - portfolio_start) / portfolio_start * 100) if portfolio_start > 0 else 0

    benchmark_start = benchmark_history[0][1]
    benchmark_end = benchmark_history[-1][1]
    benchmark_return = ((benchmark_end - benchmark_start) / benchmark_start * 100) if benchmark_start > 0 else 0

    alpha = portfolio_return - benchmark_return

    # Get benchmark name
    c.execute('SELECT name FROM benchmarks WHERE symbol = ?', (benchmark_symbol,))
    result = c.fetchone()
    benchmark_name = result[0] if result else benchmark_symbol

    conn.close()

    return {
        'portfolio_return_percent': portfolio_return,
        'benchmark_return_percent': benchmark_return,
        'alpha_percent': alpha,
        'benchmark_name': benchmark_name,
        'benchmark_symbol': benchmark_symbol,
        'outperforming': alpha > 0,
        'days': len(portfolio_history)
    }


def calculate_box3_tax(year=None, wealth=None):
    """
    Calculate Dutch Box 3 wealth tax
    Based on 2026 rates (adjust annually):
    - Tax-free allowance: €57,000 (€114,000 for couples)
    - Bracket 1 (€57k-€114k): 6.04% deemed return → 36% tax = 2.17% effective
    - Bracket 2 (€114k-€1.1M): 6.17% deemed return → 36% tax = 2.22% effective
    - Bracket 3 (€1.1M+): 6.35% deemed return → 36% tax = 2.29% effective
    """
    if year is None:
        year = datetime.now().year

    if wealth is None:
        # Get current portfolio value
        conn = sqlite3.connect(get_db_path())
        c = conn.cursor()
        c.execute('SELECT SUM(value) FROM assets')
        wealth = c.fetchone()[0] or 0
        conn.close()

    # 2026 Dutch Box 3 parameters (update these annually)
    tax_free_allowance = 57000  # €57,000 for singles, €114,000 for couples
    bracket1_limit = 114000
    bracket2_limit = 1100000

    # Deemed return rates per bracket
    bracket1_rate = 0.0604  # 6.04%
    bracket2_rate = 0.0617  # 6.17%
    bracket3_rate = 0.0635  # 6.35%

    # Tax rate on deemed return
    tax_rate = 0.36  # 36%

    # Calculate taxable wealth
    taxable_wealth = max(0, wealth - tax_free_allowance)

    if taxable_wealth == 0:
        return {
            'year': year,
            'total_wealth': wealth,
            'tax_free_allowance': tax_free_allowance,
            'taxable_wealth': 0,
            'deemed_return': 0,
            'estimated_tax': 0,
            'effective_rate': 0,
            'brackets': []
        }

    # Calculate deemed return per bracket
    brackets = []
    deemed_return = 0

    # Bracket 1: €57k - €114k
    if taxable_wealth > 0:
        bracket1_amount = min(taxable_wealth, bracket1_limit - tax_free_allowance)
        bracket1_return = bracket1_amount * bracket1_rate
        deemed_return += bracket1_return
        brackets.append({
            'name': 'Bracket 1 (€57k-€114k)',
            'amount': bracket1_amount,
            'rate': bracket1_rate,
            'deemed_return': bracket1_return
        })

    # Bracket 2: €114k - €1.1M
    if taxable_wealth > (bracket1_limit - tax_free_allowance):
        bracket2_amount = min(taxable_wealth - (bracket1_limit - tax_free_allowance),
                              bracket2_limit - bracket1_limit)
        bracket2_return = bracket2_amount * bracket2_rate
        deemed_return += bracket2_return
        brackets.append({
            'name': 'Bracket 2 (€114k-€1.1M)',
            'amount': bracket2_amount,
            'rate': bracket2_rate,
            'deemed_return': bracket2_return
        })

    # Bracket 3: €1.1M+
    if taxable_wealth > (bracket2_limit - tax_free_allowance):
        bracket3_amount = taxable_wealth - (bracket2_limit - tax_free_allowance)
        bracket3_return = bracket3_amount * bracket3_rate
        deemed_return += bracket3_return
        brackets.append({
            'name': 'Bracket 3 (€1.1M+)',
            'amount': bracket3_amount,
            'rate': bracket3_rate,
            'deemed_return': bracket3_return
        })

    # Calculate tax
    estimated_tax = deemed_return * tax_rate
    effective_rate = (estimated_tax / wealth * 100) if wealth > 0 else 0

    return {
        'year': year,
        'total_wealth': wealth,
        'tax_free_allowance': tax_free_allowance,
        'taxable_wealth': taxable_wealth,
        'deemed_return': deemed_return,
        'estimated_tax': estimated_tax,
        'effective_rate': effective_rate,
        'brackets': brackets,
        'note': 'Based on 2026 rates. Update annually for accurate calculations.'
    }


def create_january_1_snapshot(year=None):
    """
    Create Box 3 snapshot for January 1st (Dutch tax reference date)
    """
    if year is None:
        year = datetime.now().year

    snapshot_date = f'{year}-01-01'

    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    # Check if snapshot already exists
    c.execute('SELECT id FROM box3_snapshots WHERE snapshot_date = ?', (snapshot_date,))
    if c.fetchone():
        conn.close()
        return {'error': f'Snapshot for {snapshot_date} already exists'}

    # Get total wealth
    c.execute('SELECT SUM(value) FROM assets')
    total_wealth = c.fetchone()[0] or 0

    # Calculate Box 3 tax
    tax_calc = calculate_box3_tax(year, total_wealth)

    # Save snapshot
    c.execute('''INSERT INTO box3_snapshots
                 (snapshot_date, year, total_wealth, tax_free_allowance, taxable_wealth,
                  deemed_return, tax_rate, estimated_tax)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
              (snapshot_date, year, total_wealth, tax_calc['tax_free_allowance'],
               tax_calc['taxable_wealth'], tax_calc['deemed_return'],
               0.36, tax_calc['estimated_tax']))

    conn.commit()
    conn.close()

    return tax_calc


def get_dividend_withholding_summary(year=None):
    """
    Get summary of dividend withholding taxes by country (for foreign tax credit)
    """
    if year is None:
        year = datetime.now().year

    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    c.execute('''SELECT source_country,
                        SUM(total_amount) as gross_amount,
                        SUM(withholding_tax_amount) as tax_withheld,
                        SUM(net_amount) as net_received,
                        COUNT(*) as payment_count
                 FROM dividend_payments
                 WHERE payment_date LIKE ?
                 GROUP BY source_country
                 ORDER BY tax_withheld DESC''', (f'{year}%',))

    summary = []
    total_gross = 0
    total_withheld = 0
    total_net = 0

    for row in c.fetchall():
        country, gross, withheld, net, count = row
        summary.append({
            'country': country,
            'gross_dividends': gross or 0,
            'tax_withheld': withheld or 0,
            'net_received': net or gross or 0,
            'payment_count': count,
            'effective_rate': (withheld / gross * 100) if gross and withheld else 0
        })
        total_gross += gross or 0
        total_withheld += withheld or 0
        total_net += net or gross or 0

    conn.close()

    return {
        'year': year,
        'by_country': summary,
        'total_gross_dividends': total_gross,
        'total_tax_withheld': total_withheld,
        'total_net_received': total_net,
        'note': 'Foreign withholding tax may be creditable against Dutch income tax on Box 3'
    }


def export_tax_report_csv(year):
    """Export Dutch tax report as CSV (Box 3 + Dividend Withholding)"""
    import csv
    from io import StringIO

    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    # Get Box 3 snapshot for January 1st
    snapshot_date = f'{year}-01-01'
    c.execute('''SELECT total_wealth, tax_free_allowance, taxable_wealth,
                        deemed_return, estimated_tax
                 FROM box3_snapshots WHERE snapshot_date = ?''', (snapshot_date,))
    box3 = c.fetchone()

    # Get all dividends for the year with withholding tax
    c.execute('''SELECT payment_date, symbol, source_country, total_amount,
                        withholding_tax_rate, withholding_tax_amount, net_amount
                 FROM dividend_payments
                 WHERE payment_date LIKE ?
                 ORDER BY payment_date''', (f'{year}%',))
    dividends = c.fetchall()

    # Get dividend summary by country
    c.execute('''SELECT source_country, SUM(total_amount), SUM(withholding_tax_amount)
                 FROM dividend_payments
                 WHERE payment_date LIKE ?
                 GROUP BY source_country''', (f'{year}%',))
    dividend_summary = c.fetchall()

    # Get all transactions for reference
    c.execute('''SELECT transaction_date, type, symbol, quantity,
                        price_per_unit, total_value, fees
                 FROM transactions
                 WHERE transaction_date LIKE ?
                 ORDER BY transaction_date''', (f'{year}%',))
    transactions = c.fetchall()

    conn.close()

    # Create CSV
    output = StringIO()
    writer = csv.writer(output)

    # Header
    writer.writerow([f'DUTCH TAX REPORT - {year}'])
    writer.writerow(['Generated:', datetime.now().strftime('%Y-%m-%d %H:%M')])
    writer.writerow([])

    # Box 3 Wealth Tax section
    writer.writerow(['BOX 3 WEALTH TAX (Vermogensrendementsheffing)'])
    writer.writerow([f'Reference Date: January 1, {year}'])
    if box3:
        writer.writerow(['Total Wealth', f'€{box3[0]:,.2f}'])
        writer.writerow(['Tax-Free Allowance (Heffingsvrij vermogen)', f'€{box3[1]:,.2f}'])
        writer.writerow(['Taxable Wealth (Rendementsgrondslag)', f'€{box3[2]:,.2f}'])
        writer.writerow(['Deemed Return (Voordeel uit sparen en beleggen)', f'€{box3[3]:,.2f}'])
        writer.writerow(['Estimated Box 3 Tax (36% of deemed return)', f'€{box3[4]:,.2f}'])
    else:
        writer.writerow(['No Box 3 snapshot found for January 1,', year])
        writer.writerow(['Please create snapshot using the Tax Tools page'])

    writer.writerow([])
    writer.writerow([])

    # Dividend Income section
    writer.writerow(['DIVIDEND INCOME & WITHHOLDING TAX'])
    writer.writerow(['Date', 'Symbol', 'Country', 'Gross Amount', 'WHT Rate', 'Tax Withheld', 'Net Received'])
    for d in dividends:
        writer.writerow([
            d[0], d[1], d[2] or 'NL',
            f'€{d[3]:.2f}' if d[3] else '€0.00',
            f'{d[4]:.1f}%' if d[4] else '0%',
            f'€{d[5]:.2f}' if d[5] else '€0.00',
            f'€{d[6]:.2f}' if d[6] else f'€{d[3]:.2f}'
        ])

    writer.writerow([])
    writer.writerow(['WITHHOLDING TAX SUMMARY BY COUNTRY'])
    writer.writerow(['Country', 'Total Gross Dividends', 'Total Tax Withheld'])
    for country, gross, withheld in dividend_summary:
        writer.writerow([country or 'NL', f'€{gross:.2f}', f'€{withheld:.2f}' if withheld else '€0.00'])

    writer.writerow([])
    writer.writerow(['NOTE: Foreign withholding tax may be creditable against Dutch income tax'])
    writer.writerow(['Consult your tax advisor for proper filing'])

    writer.writerow([])
    writer.writerow([])

    # Transaction history for reference
    writer.writerow(['TRANSACTION HISTORY (For Reference)'])
    writer.writerow(['Date', 'Type', 'Symbol', 'Quantity', 'Price', 'Total', 'Fees'])
    for t in transactions:
        writer.writerow(t)

    return output.getvalue()


def update_benchmark_prices():
    """Fetch latest benchmark prices from Yahoo Finance"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    c.execute('SELECT id, symbol FROM benchmarks WHERE is_active = 1')
    benchmarks = c.fetchall()

    for benchmark_id, symbol in benchmarks:
        try:
            price = fetch_stock_price(symbol)
            if price:
                c.execute('''INSERT INTO benchmark_history (benchmark_id, symbol, price, date)
                             VALUES (?, ?, ?, datetime('now'))''',
                          (benchmark_id, symbol, price))
        except Exception as e:
            print(f"Failed to update benchmark {symbol}: {e}")

    conn.commit()
    conn.close()


def initialize_benchmark_history():
    """Fetch historical data for benchmarks aligned with portfolio start date"""
    import urllib.request
    from datetime import datetime, timedelta
    import time

    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    # Find the earliest date in portfolio history
    c.execute('SELECT MIN(date) FROM portfolio_history WHERE total_value > 0')
    portfolio_start = c.fetchone()[0]

    if not portfolio_start:
        # No portfolio data yet, use 365 days default
        end_date = datetime.now()
        start_date = end_date - timedelta(days=365)
    else:
        # Align with portfolio start date
        start_date = datetime.fromisoformat(portfolio_start)
        end_date = datetime.now()
        print(f"Portfolio starts at {portfolio_start}, fetching benchmark data from that date...")

    c.execute('SELECT id, symbol FROM benchmarks WHERE is_active = 1')
    benchmarks = c.fetchall()

    for benchmark_id, symbol in benchmarks:
        # Check if we already have data covering the portfolio period
        c.execute('''SELECT MIN(date), MAX(date), COUNT(*)
                     FROM benchmark_history
                     WHERE benchmark_id = ?''', (benchmark_id,))
        result = c.fetchone()
        min_date, max_date, count = result

        # If we have good coverage, skip
        if count > 30 and min_date and portfolio_start and min_date <= portfolio_start:
            print(f"{symbol} already has data from {min_date}")
            continue

        # Clear existing data and refetch to ensure alignment
        print(f"Fetching historical data for {symbol} from {start_date.date()}...")
        c.execute('DELETE FROM benchmark_history WHERE benchmark_id = ?', (benchmark_id,))

        try:
            # Yahoo Finance historical data API
            period1 = int(start_date.timestamp())
            period2 = int(end_date.timestamp())
            url = f"https://query1.finance.yahoo.com/v7/finance/download/{symbol}?period1={period1}&period2={period2}&interval=1d&events=history"

            response = urllib.request.urlopen(url, timeout=10)
            data = response.read().decode('utf-8')

            lines = data.strip().split('\n')[1:]  # Skip header
            for line in lines:
                parts = line.split(',')
                if len(parts) >= 5:
                    date = parts[0]  # YYYY-MM-DD format
                    close_price = float(parts[4])  # Closing price

                    c.execute('''INSERT OR IGNORE INTO benchmark_history
                                 (benchmark_id, symbol, price, date)
                                 VALUES (?, ?, ?, ?)''',
                              (benchmark_id, symbol, close_price, date))

            print(f"Loaded {len(lines)} days for {symbol}")
            time.sleep(3)  # Longer delay between requests to avoid rate limiting

        except urllib.error.HTTPError as e:
            if e.code == 429:
                print(f"Rate limited by Yahoo Finance. Benchmark data will be collected gradually by auto-sync.")
            else:
                print(f"Failed to fetch {symbol}: HTTP {e.code}")
        except Exception as e:
            print(f"Failed to fetch {symbol}: {e}")

    conn.commit()
    conn.close()
    print("Benchmark history initialization complete!")


def backfill_missing_benchmark_history():
    """Backfill missing benchmark history days using Yahoo Finance v8 chart API.
    Runs on startup to fill gaps from server downtime."""
    import urllib.request
    import time

    conn = sqlite3.connect(get_db_path(), timeout=30)
    c = conn.cursor()

    c.execute('SELECT id, symbol FROM benchmarks WHERE is_active = 1')
    benchmarks = c.fetchall()

    total_backfilled = 0

    for benchmark_id, symbol in benchmarks:
        # Get existing dates for this benchmark (only clean date entries, no timestamps)
        c.execute('''SELECT DISTINCT DATE(date) FROM benchmark_history
                     WHERE benchmark_id = ? AND date NOT LIKE '%:%'
                     ORDER BY DATE(date)''', (benchmark_id,))
        existing_dates = set(row[0] for row in c.fetchall())

        if not existing_dates:
            continue

        first_date = min(existing_dates)
        last_date = max(existing_dates)
        today = datetime.now().strftime('%Y-%m-%d')

        # Check if there are gaps between last_date and yesterday
        yesterday = (datetime.now() - timedelta(days=1)).strftime('%Y-%m-%d')
        if last_date >= yesterday:
            continue  # Already up to date

        # Fetch data from last_date to today using v8 chart API
        start_dt = datetime.fromisoformat(last_date) + timedelta(days=1)
        end_dt = datetime.now()

        period1 = int(start_dt.timestamp())
        period2 = int(end_dt.timestamp())

        try:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?period1={period1}&period2={period2}&interval=1d"
            req = urllib.request.Request(url)
            req.add_header('User-Agent', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36')

            with urllib.request.urlopen(req, timeout=10) as response:
                data = json.loads(response.read().decode())

            result = data['chart']['result'][0]
            timestamps = result.get('timestamp', [])
            closes = result['indicators']['quote'][0].get('close', [])

            filled = 0
            for i, ts in enumerate(timestamps):
                if closes[i] is None:
                    continue
                date_str = datetime.fromtimestamp(ts).strftime('%Y-%m-%d')
                if date_str not in existing_dates:
                    c.execute('''INSERT OR IGNORE INTO benchmark_history
                                 (benchmark_id, symbol, price, date)
                                 VALUES (?, ?, ?, ?)''',
                              (benchmark_id, symbol, closes[i], date_str))
                    filled += 1

            if filled > 0:
                print(f"  [BENCHMARK] {symbol}: backfilled {filled} missing days")
                total_backfilled += filled

            time.sleep(1)  # Rate limit

        except Exception as e:
            print(f"  [BENCHMARK] Failed to backfill {symbol}: {e}")

    conn.commit()
    conn.close()

    if total_backfilled > 0:
        print(f"[BENCHMARK] Done! Backfilled {total_backfilled} total benchmark data points")
    else:
        print("[BENCHMARK] No missing benchmark data - all up to date!")

    return total_backfilled


def create_portfolio_snapshot():
    """Create daily portfolio snapshot for TWR calculation"""
    conn = sqlite3.connect(get_db_path())
    c = conn.cursor()

    # Get today's date
    today = datetime.now().date().isoformat()

    # Check if snapshot already exists for today
    c.execute('SELECT id FROM portfolio_snapshots WHERE date = ?', (today,))
    if c.fetchone():
        conn.close()
        return  # Already have today's snapshot

    # Get total portfolio value
    c.execute('SELECT SUM(value) FROM assets')
    total_value = c.fetchone()[0] or 0

    # Get total invested (sum of deposits - withdrawals)
    c.execute('''SELECT
                    SUM(CASE WHEN type = 'deposit' THEN total_value ELSE 0 END) -
                    SUM(CASE WHEN type = 'withdrawal' THEN total_value ELSE 0 END)
                 FROM transactions''')
    total_invested = c.fetchone()[0] or 0

    # Get today's cash flow
    c.execute('''SELECT
                    SUM(CASE WHEN type = 'deposit' THEN total_value
                             WHEN type = 'withdrawal' THEN -total_value
                             ELSE 0 END)
                 FROM transactions
                 WHERE DATE(transaction_date) = ?''', (today,))
    cash_flow = c.fetchone()[0] or 0

    # Insert snapshot
    c.execute('''INSERT INTO portfolio_snapshots (date, total_value, total_invested, cash_flow)
                 VALUES (?, ?, ?, ?)''', (today, total_value, total_invested, cash_flow))

    conn.commit()
    conn.close()


MANIFEST = """{
  "name": "WealthSync",
  "short_name": "WealthSync",
  "start_url": "/",
  "display": "standalone",
  "background_color": "#0a0e14",
  "theme_color": "#00ff88"
}"""

SERVICE_WORKER = """
self.addEventListener('install', e => {
  e.waitUntil(caches.open('ws-v1').then(c => c.addAll(['/'])));
});
"""

LOGIN_HTML = """<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Login - WealthSync</title>
    <style>
        * { margin: 0; padding: 0; box-sizing: border-box; }
        body {
            font-family: -apple-system, sans-serif;
            background: linear-gradient(135deg, #0a0e14 0%, #1a1f2e 100%);
            color: #fff;
            display: flex;
            justify-content: center;
            align-items: center;
            min-height: 100vh;
            padding: 20px;
        }
        .login-container {
            background: rgba(42, 52, 65, 0.5);
            backdrop-filter: blur(10px);
            border-radius: 16px;
            padding: 40px;
            width: 100%;
            max-width: 400px;
            border: 1px solid rgba(255, 255, 255, 0.1);
        }
        h1 {
            font-size: 32px;
            font-weight: 900;
            background: linear-gradient(135deg, #00ff88, #0066ff);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
            margin-bottom: 30px;
            text-align: center;
        }
        .form-group {
            margin-bottom: 20px;
        }
        label {
            display: block;
            margin-bottom: 8px;
            font-weight: 600;
            color: #a0aec0;
        }
        input, textarea {
            width: 100%;
            padding: 12px;
            background: rgba(10, 14, 20, 0.5);
            border: 1px solid rgba(255, 255, 255, 0.1);
            border-radius: 8px;
            color: #fff;
            font-size: 16px;
            font-family: inherit;
        }
        textarea {
            resize: vertical;
        }
        input:focus, textarea:focus {
            outline: none;
            border-color: #00ff88;
        }
        .btn {
            width: 100%;
            background: linear-gradient(135deg, #00ff88, #00cc6f);
            color: #0a0e14;
            border: none;
            padding: 14px;
            border-radius: 8px;
            font-weight: 700;
            font-size: 16px;
            cursor: pointer;
            margin-top: 10px;
        }
        .btn:hover {
            transform: translateY(-2px);
            box-shadow: 0 4px 12px rgba(0, 255, 136, 0.3);
        }
        .error {
            background: rgba(255, 68, 68, 0.2);
            border: 1px solid #ff4444;
            padding: 12px;
            border-radius: 8px;
            margin-bottom: 20px;
            display: none;
        }
        .toggle-form {
            text-align: center;
            margin-top: 20px;
            color: #a0aec0;
        }
        .toggle-form a {
            color: #00ff88;
            text-decoration: none;
            font-weight: 600;
        }
        .toggle-form a:hover {
            text-decoration: underline;
        }
    </style>
</head>
<body>
    <div class="login-container">
        <h1>WealthSync</h1>
        <div id="error" class="error"></div>
        <form id="loginForm">
            <div class="form-group">
                <label for="username">Username</label>
                <input type="text" id="username" name="username" required autofocus>
            </div>
            <div class="form-group">
                <label for="password">Password</label>
                <input type="password" id="password" name="password" required>
            </div>
            <button type="submit" class="btn">Log In</button>
        </form>
        <div class="toggle-form">
            Don't have an account? <a href="/register">Register</a>
        </div>
    </div>

    <script>
        document.getElementById('loginForm').addEventListener('submit', async (e) => {
            e.preventDefault();
            const username = document.getElementById('username').value;
            const password = document.getElementById('password').value;
            const errorDiv = document.getElementById('error');

            try {
                const response = await fetch('/api/auth/login', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ username, password })
                });

                const data = await response.json();

                if (data.success) {
                    window.location.href = '/';
                } else {
                    errorDiv.textContent = data.error || 'Login failed';
                    errorDiv.style.display = 'block';
                }
            } catch (error) {
                errorDiv.textContent = 'Network error. Please try again.';
                errorDiv.style.display = 'block';
            }
        });
    </script>
</body>
</html>
"""

REGISTER_HTML = """<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Register - WealthSync</title>
    <style>
        * { margin: 0; padding: 0; box-sizing: border-box; }
        body {
            font-family: -apple-system, sans-serif;
            background: linear-gradient(135deg, #0a0e14 0%, #1a1f2e 100%);
            color: #fff;
            display: flex;
            justify-content: center;
            align-items: center;
            min-height: 100vh;
            padding: 20px;
        }
        .register-container {
            background: rgba(42, 52, 65, 0.5);
            backdrop-filter: blur(10px);
            border-radius: 16px;
            padding: 40px;
            width: 100%;
            max-width: 400px;
            border: 1px solid rgba(255, 255, 255, 0.1);
        }
        h1 {
            font-size: 32px;
            font-weight: 900;
            background: linear-gradient(135deg, #00ff88, #0066ff);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
            margin-bottom: 30px;
            text-align: center;
        }
        .form-group {
            margin-bottom: 20px;
        }
        label {
            display: block;
            margin-bottom: 8px;
            font-weight: 600;
            color: #a0aec0;
        }
        input, textarea {
            width: 100%;
            padding: 12px;
            background: rgba(10, 14, 20, 0.5);
            border: 1px solid rgba(255, 255, 255, 0.1);
            border-radius: 8px;
            color: #fff;
            font-size: 16px;
            font-family: inherit;
        }
        textarea {
            resize: vertical;
        }
        input:focus, textarea:focus {
            outline: none;
            border-color: #00ff88;
        }
        .btn {
            width: 100%;
            background: linear-gradient(135deg, #00ff88, #00cc6f);
            color: #0a0e14;
            border: none;
            padding: 14px;
            border-radius: 8px;
            font-weight: 700;
            font-size: 16px;
            cursor: pointer;
            margin-top: 10px;
        }
        .btn:hover {
            transform: translateY(-2px);
            box-shadow: 0 4px 12px rgba(0, 255, 136, 0.3);
        }
        .error {
            background: rgba(255, 68, 68, 0.2);
            border: 1px solid #ff4444;
            padding: 12px;
            border-radius: 8px;
            margin-bottom: 20px;
            display: none;
        }
        .success {
            background: rgba(0, 255, 136, 0.2);
            border: 1px solid #00ff88;
            padding: 12px;
            border-radius: 8px;
            margin-bottom: 20px;
            display: none;
        }
        .toggle-form {
            text-align: center;
            margin-top: 20px;
            color: #a0aec0;
        }
        .toggle-form a {
            color: #00ff88;
            text-decoration: none;
            font-weight: 600;
        }
        .toggle-form a:hover {
            text-decoration: underline;
        }
    </style>
</head>
<body>
    <div class="register-container">
        <h1>WealthSync</h1>
        <div id="error" class="error"></div>
        <div id="success" class="success"></div>
        <form id="registerForm">
            <div class="form-group">
                <label for="username">Username</label>
                <input type="text" id="username" name="username" required autofocus>
            </div>
            <div class="form-group">
                <label for="email">Email (optional)</label>
                <input type="email" id="email" name="email">
            </div>
            <div class="form-group">
                <label for="password">Password</label>
                <input type="password" id="password" name="password" required>
            </div>
            <div class="form-group">
                <label for="confirm_password">Confirm Password</label>
                <input type="password" id="confirm_password" name="confirm_password" required>
            </div>
            <button type="submit" class="btn">Register</button>
        </form>
        <div class="toggle-form">
            Already have an account? <a href="/login">Log In</a>
        </div>
    </div>

    <script>
        document.getElementById('registerForm').addEventListener('submit', async (e) => {
            e.preventDefault();
            const username = document.getElementById('username').value;
            const email = document.getElementById('email').value;
            const password = document.getElementById('password').value;
            const confirmPassword = document.getElementById('confirm_password').value;
            const errorDiv = document.getElementById('error');
            const successDiv = document.getElementById('success');

            errorDiv.style.display = 'none';
            successDiv.style.display = 'none';

            if (password !== confirmPassword) {
                errorDiv.textContent = 'Passwords do not match';
                errorDiv.style.display = 'block';
                return;
            }

            if (password.length < 4) {
                errorDiv.textContent = 'Password must be at least 4 characters';
                errorDiv.style.display = 'block';
                return;
            }

            try {
                const response = await fetch('/api/auth/register', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ username, password, email })
                });

                const data = await response.json();

                if (data.success) {
                    successDiv.textContent = 'Registration successful! Redirecting...';
                    successDiv.style.display = 'block';
                    setTimeout(() => {
                        window.location.href = '/';
                    }, 1000);
                } else {
                    errorDiv.textContent = data.error || 'Registration failed';
                    errorDiv.style.display = 'block';
                }
            } catch (error) {
                errorDiv.textContent = 'Network error. Please try again.';
                errorDiv.style.display = 'block';
            }
        });
    </script>
</body>
</html>
"""

HTML = """<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>WealthSync</title>
    <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>
    <script src="https://cdn.jsdelivr.net/npm/chartjs-plugin-datalabels@2.2.0/dist/chartjs-plugin-datalabels.min.js"></script>
    <style>
        * { margin: 0; padding: 0; box-sizing: border-box; }
        body {
            font-family: -apple-system, sans-serif;
            background: #0a0e14;
            color: #fff;
            padding: 20px;
            max-width: 1400px;
            margin: 0 auto;
        }
        .header {
            display: flex;
            justify-content: space-between;
            margin-bottom: 30px;
            padding-bottom: 20px;
            border-bottom: 2px solid #2a3441;
        }
        h1 {
            font-size: 32px;
            font-weight: 900;
            background: linear-gradient(135deg, #00ff88, #0066ff);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
        }
        .header-btns { display: flex; gap: 12px; }
        .btn {
            background: #00ff88;
            color: #0a0e14;
            border: none;
            padding: 12px 24px;
            border-radius: 8px;
            font-weight: 600;
            cursor: pointer;
        }
        .btn:hover { transform: translateY(-2px); }
        .success-banner {
            background: rgba(0, 255, 136, 0.1);
            border: 1px solid #00ff88;
            padding: 16px;
            border-radius: 12px;
            margin-bottom: 20px;
            display: none;
        }
        .success-banner.show { display: block; color: #00ff88; }
        .card {
            background: #151a23;
            border: 1px solid #2a3441;
            border-radius: 16px;
            padding: 24px;
            margin-bottom: 20px;
        }
        .big-number { font-size: 42px; font-weight: 700; }
        .tabs {
            display: flex;
            gap: 8px;
            margin-bottom: 20px;
        }
        .tab {
            padding: 12px 24px;
            background: #1e2530;
            border-radius: 8px;
            cursor: pointer;
        }
        .tab.active {
            background: #00ff88;
            color: #0a0e14;
        }
        .view { display: none; }
        .view.active { display: block; }
        .form-group { margin: 16px 0; }
        .form-group label {
            display: block;
            margin-bottom: 8px;
            color: #a8b2c1;
        }
        .form-group input, .form-group textarea {
            width: 100%;
            padding: 12px;
            background: #1e2530;
            border: 1px solid #2a3441;
            border-radius: 8px;
            color: white;
            font-size: 16px;
            font-family: inherit;
        }
        .form-group textarea {
            resize: vertical;
        }
        .status-badge {
            padding: 6px 12px;
            border-radius: 6px;
            font-size: 12px;
            font-weight: 600;
        }
        .connected {
            background: rgba(0, 255, 136, 0.1);
            color: #00ff88;
        }
        .disconnected {
            background: rgba(255, 51, 102, 0.1);
            color: #ff3366;
        }
        .modal {
            display: none;
            position: fixed;
            top: 0;
            left: 0;
            width: 100%;
            height: 100%;
            background: rgba(0, 0, 0, 0.8);
            z-index: 1000;
            justify-content: center;
            align-items: center;
        }
        .modal.show {
            display: flex;
        }
        .modal-content {
            background: #151a23;
            padding: 32px;
            border-radius: 16px;
            max-width: 600px;
            width: 90%;
            max-height: 90vh;
            overflow-y: auto;
        }
        .asset-card {
            background: #1e2530;
            padding: 16px;
            border-radius: 8px;
            margin-bottom: 12px;
            display: flex;
            justify-content: space-between;
            align-items: center;
        }
        .asset-actions {
            display: flex;
            gap: 8px;
        }
        .btn-small {
            padding: 6px 12px;
            font-size: 14px;
            background: #2a3441;
            color: #fff;
            border: none;
            border-radius: 6px;
            cursor: pointer;
        }
        .btn-small:hover {
            background: #3a4451;
        }
        .btn-small.active {
            background: #00ff88;
            color: #0d1117;
        }
        .btn-danger {
            background: #ff3366;
        }
        .btn-danger:hover {
            background: #cc2952;
        }
        select {
            width: 100%;
            padding: 12px;
            background: #1e2530;
            border: 1px solid #2a3441;
            border-radius: 8px;
            color: white;
            font-size: 16px;
        }
        .alert-item {
            background: #2a3441;
            padding: 12px;
            border-radius: 6px;
            margin-bottom: 8px;
            display: flex;
            justify-content: space-between;
            align-items: center;
        }
        .search-box {
            width: 100%;
            padding: 12px;
            background: #1e2530;
            border: 1px solid #2a3441;
            border-radius: 8px;
            color: white;
            font-size: 16px;
            margin-bottom: 16px;
        }
        .info-icon {
            display: inline-block;
            width: 18px;
            height: 18px;
            background: #2a3441;
            color: #a8b2c1;
            border-radius: 50%;
            text-align: center;
            line-height: 18px;
            font-size: 12px;
            font-weight: bold;
            cursor: help;
            margin-left: 8px;
            position: relative;
        }
        .info-icon:hover {
            background: #3a4451;
            color: #00ff88;
        }
        .tooltip {
            visibility: hidden;
            position: absolute;
            z-index: 1000;
            background: #2a3441;
            color: #e0e0e0;
            padding: 12px 16px;
            border-radius: 8px;
            font-size: 13px;
            font-weight: normal;
            line-height: 1.5;
            width: 280px;
            top: 25px;
            right: 0;
            box-shadow: 0 4px 12px rgba(0,0,0,0.3);
            border: 1px solid #3a4451;
        }
        .info-icon:hover .tooltip {
            visibility: visible;
        }
        .card-header-with-info {
            display: flex;
            justify-content: space-between;
            align-items: center;
            margin-bottom: 16px;
        }
        .metric-box {
            background: #1e2530;
            padding: 16px;
            border-radius: 12px;
            border: 1px solid #2a3441;
        }
        .metric-box label {
            color: #a8b2c1;
            font-size: 14px;
            display: block;
            margin-bottom: 8px;
        }
        .metric-value {
            font-size: 28px;
            font-weight: 700;
            color: #00ff88;
        }
        .metric-box small {
            color: #6b7280;
            font-size: 12px;
            display: block;
            margin-top: 4px;
        }
        @media (max-width: 768px) {
            body {
                padding: 10px;
            }
            h1 {
                font-size: 24px;
            }
            .header {
                flex-direction: column;
                gap: 12px;
            }
            .header-btns {
                width: 100%;
            }
            .btn {
                width: 100%;
            }
            .tabs {
                overflow-x: auto;
            }
        }
    </style>
</head>
<body>
    <div class="header">
        <h1 onclick="switchView('dashboard')" style="cursor: pointer;">WealthSync</h1>
        <div class="header-btns">
            <button class="btn" onclick="updateAllPrices()" id="btnUpdateAll">Update All</button>
            <button class="btn" onclick="location.reload()" id="btnRefresh">Refresh</button>
            <select id="langSelect" style="padding: 8px 12px; background: #1e2530; color: white; border: 1px solid #2a3441; border-radius: 8px; cursor: pointer;">
                <option value="nl">🇳🇱 NL</option>
                <option value="en">🇬🇧 EN</option>
            </select>
        </div>
    </div>

    <div class="success-banner" id="successBanner"></div>

    <div class="tabs">
        <div class="tab active" onclick="switchView('dashboard')">Dashboard</div>
        <div class="tab" onclick="switchView('charts')">Charts & History</div>
        <div class="tab" onclick="switchView('dividends')">Income & Dividends</div>
        <div class="tab" onclick="switchView('transactions')">Transactions</div>
        <div class="tab" onclick="switchView('planning')">Goals & Planning</div>
        <div class="tab" onclick="switchView('alerts')">Alerts</div>
        <div class="tab" onclick="switchView('settings')">Settings</div>
    </div>
    
    <!-- Dashboard View (merged Portfolio + Analytics + Performance) -->
    <div class="view active" id="dashboardView">
        <div class="card">
            <div class="big-number" id="totalValue">€0</div>
            <p style="color: #a8b2c1; margin-top: 8px;" data-i18n="totalPortfolioValue">Total Portfolio Value</p>
        </div>

        <!-- Return & Risk Metrics in 2 columns -->
        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 20px;">
            <div class="card">
                <div class="card-header-with-info">
                    <h3 style="margin: 0;" data-i18n="returnAnalysis">Return Analysis</h3>
                    <span class="info-icon">?
                        <span class="tooltip" data-i18n="returnAnalysisTooltip">Summary of your portfolio's financial performance. Total Gain shows profit/loss in euros. ROI (Return on Investment) shows the percentage gain/loss. Annualized Return estimates yearly performance. Total Invested is how much you've invested.</span>
                    </span>
                </div>
                <div style="margin-top: 16px;">
                    <div class="metric-box" style="margin-bottom: 12px;">
                        <label data-i18n="totalGain">Total Gain</label>
                        <div class="metric-value" id="totalGainValue">€--</div>
                        <small data-i18n="profitLossEuros">Profit/Loss in euros</small>
                    </div>
                    <div class="metric-box" style="margin-bottom: 12px;">
                        <label data-i18n="roi">ROI</label>
                        <div class="metric-value" id="roiValue">--%</div>
                        <small data-i18n="returnOnInvestment">Return on Investment</small>
                    </div>
                    <div class="metric-box" style="margin-bottom: 12px;">
                        <label data-i18n="annualizedReturn">Annualized Return</label>
                        <div class="metric-value" id="annualizedReturnValue">--%</div>
                        <small data-i18n="estimatedYearlyPerf">Estimated yearly performance</small>
                    </div>
                    <div class="metric-box">
                        <label data-i18n="totalInvested">Total Invested</label>
                        <div class="metric-value" id="totalCostValue">€--</div>
                        <small data-i18n="amountInvested">Amount invested</small>
                    </div>
                </div>
            </div>

            <div class="card">
                <div class="card-header-with-info">
                    <h3 style="margin: 0;" data-i18n="riskMetrics">Risk Metrics</h3>
                    <span class="info-icon">?
                        <span class="tooltip" data-i18n="riskMetricsTooltip">Measures of portfolio risk and volatility. Sharpe Ratio shows risk-adjusted returns (higher is better). Beta measures correlation with the market. Volatility shows price fluctuation. Max Drawdown is the largest peak-to-trough decline. VaR estimates potential daily loss at 95% confidence.</span>
                    </span>
                </div>
                <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-top: 16px;">
                    <div class="metric-box">
                        <label data-i18n="sharpeRatio">Sharpe Ratio</label>
                        <div class="metric-value" id="sharpeValue">--</div>
                    </div>
                    <div class="metric-box">
                        <label data-i18n="beta">Beta</label>
                        <div class="metric-value" id="betaValue">--</div>
                    </div>
                    <div class="metric-box">
                        <label data-i18n="volatility">Volatility</label>
                        <div class="metric-value" id="volValue">--%</div>
                    </div>
                    <div class="metric-box">
                        <label data-i18n="maxDrawdown">Max Drawdown</label>
                        <div class="metric-value" id="drawdownValue">--%</div>
                    </div>
                    <div class="metric-box">
                        <label data-i18n="valueAtRisk">Value at Risk (95%)</label>
                        <div class="metric-value" id="varValue">€--</div>
                        <small data-i18n="dailyVaR">Daily VaR</small>
                    </div>
                    <div class="metric-box">
                        <label data-i18n="riskRating">Risk Rating</label>
                        <div class="metric-value" id="riskRating" style="font-size: 14px;">--</div>
                    </div>
                </div>
            </div>
        </div>

        <!-- Benchmark Comparison -->
        <div class="card">
            <div class="card-header-with-info">
                <h3 style="margin: 0;" data-i18n="benchmarkComparison">Benchmark Comparison</h3>
                <span class="info-icon">?
                    <span class="tooltip" data-i18n="benchmarkTooltip">Compare your portfolio performance against market indices like the S&P 500. Alpha shows how much you outperformed (positive) or underperformed (negative) the benchmark. Select different time periods to see how your returns compare over various timeframes.</span>
                </span>
            </div>
            <div style="display: flex; gap: 16px; margin: 16px 0; flex-wrap: wrap;">
                <div>
                    <label style="display: block; margin-bottom: 4px; color: #a8b2c1; font-size: 14px;" data-i18n="benchmark">Benchmark</label>
                    <select id="benchmarkSelector" onchange="loadBenchmarkComparison()" style="max-width: 250px;">
                        <option value="^GSPC">S&P 500</option>
                        <option value="URTH">MSCI World</option>
                        <option value="^IXIC">NASDAQ Composite</option>
                        <option value="^STOXX50E">Euro Stoxx 50</option>
                        <option value="^AEX">AEX</option>
                    </select>
                </div>
                <div>
                    <label style="display: block; margin-bottom: 4px; color: #a8b2c1; font-size: 14px;" data-i18n="timePeriod">Time Period</label>
                    <select id="benchmarkPeriod" onchange="loadBenchmarkComparison()" style="max-width: 150px;">
                        <option value="1" data-i18n="oneDay">1 Day</option>
                        <option value="7" data-i18n="oneWeek">1 Week</option>
                        <option value="30" data-i18n="oneMonth">1 Month</option>
                        <option value="90" data-i18n="threeMonths">3 Months</option>
                        <option value="365" selected data-i18n="oneYear">1 Year</option>
                        <option value="all" data-i18n="allTime">All Time</option>
                    </select>
                </div>
            </div>
            <div id="benchmarkComparison" data-i18n="loading">Loading...</div>
        </div>

        <!-- Asset List -->
        <div class="card">
            <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px;">
                <div style="display: flex; align-items: center;">
                    <h3 style="margin: 0;" data-i18n="yourAssets">Your Assets</h3>
                    <span class="info-icon">?
                        <span class="tooltip" data-i18n="assetsTooltip">All assets in your portfolio including stocks, ETFs, crypto, and commodities. Assets synced from Trading212 or Bitvavo update automatically every 5 minutes. Click on any asset to view details, edit, or delete it.</span>
                    </span>
                </div>
                <button class="btn" onclick="openAddAsset()" data-i18n="addAsset">+ Add Asset</button>
            </div>
            <input type="text" class="search-box" id="searchBox" data-i18n-placeholder="searchAssets" placeholder="Search assets..." oninput="filterAssets()">
            <div id="assetList" data-i18n="loadingAssets">Loading assets...</div>
        </div>
    </div>

    <!-- Charts & History View (merged Charts + Allocation) -->
    <div class="view" id="chartsView">
        <!-- Portfolio Growth by Type -->
        <div class="card">
            <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px;">
                <div style="display: flex; align-items: center;">
                    <h3 style="margin: 0;" data-i18n="portfolioGrowthByType">Portfolio Growth by Asset Type</h3>
                    <span class="info-icon">?
                        <span class="tooltip" data-i18n="chartsTooltip">Visualizes how each asset category (ETFs, Crypto, Commodities, Stocks) has performed over time. Select different time periods to see short-term or long-term trends. Charts show the euro value of each asset type at different points in time.</span>
                    </span>
                </div>
                <div style="display: flex; gap: 8px;">
                    <button class="btn-small active" onclick="loadChartsWithPeriod(1, this)" data-period="day" data-i18n="day">Day</button>
                    <button class="btn-small" onclick="loadChartsWithPeriod(7, this)" data-period="week" data-i18n="week">Week</button>
                    <button class="btn-small" onclick="loadChartsWithPeriod(30, this)" data-period="month" data-i18n="month">Month</button>
                    <button class="btn-small" onclick="loadChartsWithPeriod(365, this)" data-period="year" data-i18n="year">Year</button>
                    <button class="btn-small" onclick="loadChartsWithPeriod(9999, this)" data-period="all" data-i18n="allTime">All Time</button>
                </div>
            </div>
            <div id="individualChartsContainer" style="display: grid; grid-template-columns: repeat(2, 1fr); gap: 20px;">
                <!-- Asset type charts will be dynamically inserted here -->
            </div>
        </div>

        <!-- Portfolio Allocation -->
        <div class="card">
            <div class="card-header-with-info">
                <h3 style="margin: 0;" data-i18n="portfolioAllocation">Portfolio Allocation</h3>
                <span class="info-icon">?
                    <span class="tooltip" data-i18n="allocationTooltip">Shows how your portfolio is distributed across different asset types, regions, and sectors. Diversification helps reduce risk by spreading investments across multiple categories. The pie charts display the percentage allocation of your total portfolio value.</span>
                </span>
            </div>

            <!-- Pie Charts Grid -->
            <div style="display: grid; grid-template-columns: repeat(3, 1fr); gap: 24px; margin: 24px 0;">
                <!-- Type Allocation -->
                <div style="text-align: center;">
                    <h4 style="margin-bottom: 12px;" data-i18n="byAssetType">By Asset Type</h4>
                    <div style="max-width: 250px; margin: 0 auto;">
                        <canvas id="typeAllocationChart"></canvas>
                    </div>
                </div>

                <!-- Sector Allocation -->
                <div style="text-align: center;">
                    <h4 style="margin-bottom: 12px;" data-i18n="bySector">By Sector</h4>
                    <div style="max-width: 250px; margin: 0 auto;">
                        <canvas id="sectorAllocationChart"></canvas>
                    </div>
                </div>

                <!-- Geographic Allocation -->
                <div style="text-align: center;">
                    <h4 style="margin-bottom: 12px;" data-i18n="byGeography">By Geography</h4>
                    <div style="max-width: 250px; margin: 0 auto;">
                        <canvas id="geoAllocationChart"></canvas>
                    </div>
                </div>
            </div>

            <!-- Concentration Risk -->
            <div class="card" style="background: #1e2530; margin-top: 20px;">
                <strong data-i18n="concentrationRating">Concentration Rating:</strong>
                <div id="concentrationRating" style="font-size: 24px; margin-top: 8px; color: #00ff88;">--</div>
            </div>
        </div>
    </div>

    <div class="view" id="dividendsView">
        <div class="card">
            <h3 data-i18n="incomeDividends">Income & Dividends</h3>
            <div style="display: grid; grid-template-columns: 1fr 1fr 1fr 1fr; gap: 16px; margin-top: 16px;">
                <div class="metric-box">
                    <label data-i18n="annualIncome">Annual Income</label>
                    <div class="metric-value" id="divAnnual">€0</div>
                </div>
                <div class="metric-box">
                    <label data-i18n="monthlyAverage">Monthly Average</label>
                    <div class="metric-value" id="divMonthly">€0</div>
                </div>
                <div class="metric-box">
                    <label data-i18n="portfolioYield">Portfolio Yield</label>
                    <div class="metric-value" id="divYield">0%</div>
                </div>
                <div class="metric-box">
                    <label data-i18n="growthRate">Growth Rate</label>
                    <div class="metric-value" id="divGrowth">0%</div>
                </div>
            </div>
        </div>
        <div class="card">
            <h3 data-i18n="dividendCalendar">Dividend Calendar</h3>
            <div id="dividendCalendar" style="margin-top: 16px;" data-i18n="loading">Loading...</div>
        </div>
    </div>

    <div class="view" id="alertsView">
        <div class="card">
            <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px;">
                <h3 data-i18n="priceAlerts">Price Alerts</h3>
                <button class="btn" onclick="openAddAlert()" data-i18n="addAlert">+ Add Alert</button>
            </div>
            <div id="alertsList" data-i18n="loadingAlerts">Loading alerts...</div>
        </div>
    </div>

    <div class="view" id="transactionsView">
        <!-- Realized Gains/Losses Summary -->
        <div class="card">
            <div class="card-header-with-info">
                <h3 style="margin: 0;" data-i18n="realizedGainsLosses">Realized Gains & Losses</h3>
                <span class="info-icon">?
                    <span class="tooltip" data-i18n="realizedTooltip">Shows profit or loss from assets you have sold. Calculated as (Sell Price - Average Purchase Price) × Quantity Sold. Only includes completed sell transactions.</span>
                </span>
            </div>
            <div id="realizedGainsSummary" style="margin: 16px 0;">
                <div style="display: grid; grid-template-columns: repeat(3, 1fr); gap: 16px; margin-bottom: 20px;">
                    <div class="metric-box">
                        <label data-i18n="totalRealizedGainLoss">Total Realized Gain/Loss</label>
                        <div class="metric-value" id="totalRealizedGain">€--</div>
                    </div>
                    <div class="metric-box">
                        <label data-i18n="totalSold">Total Sold</label>
                        <div class="metric-value" id="totalSoldValue">€--</div>
                    </div>
                    <div class="metric-box">
                        <label data-i18n="numberOfSales">Number of Sales</label>
                        <div class="metric-value" id="totalSalesCount">--</div>
                    </div>
                </div>
            </div>
            <div id="realizedGainsList" data-i18n="loadingRealizedGains">Loading realized gains...</div>
        </div>

        <!-- Transaction History -->
        <div class="card">
            <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px;">
                <h3 data-i18n="transactionHistory">Transaction History</h3>
                <button class="btn" onclick="openAddTransaction()" data-i18n="addTransaction">+ Add Transaction</button>
            </div>
            <div id="transactionsList" data-i18n="loadingTransactions">Loading transactions...</div>
        </div>
    </div>

    <!-- Goals & Planning View (merged Goals + Tools + Tax) -->
    <div class="view" id="planningView">
        <!-- Financial Goals -->
        <div class="card">
            <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px;">
                <h3 data-i18n="financialGoals">Financial Goals</h3>
                <button class="btn" onclick="openAddGoal()" data-i18n="addGoal">+ Add Goal</button>
            </div>
            <div id="goalsList" data-i18n="loadingGoals">Loading goals...</div>
        </div>

        <!-- Retirement Calculator -->
        <div class="card">
            <h3 data-i18n="retirementCalculator">Retirement Calculator</h3>

            <!-- Calculator Mode Toggle -->
            <div style="display: flex; gap: 8px; margin-bottom: 20px;">
                <button class="btn-small active" id="retireModeForward" onclick="setRetirementMode('forward')" data-i18n="calcFutureValue">Calculate Future Value</button>
                <button class="btn-small" id="retireModeReverse" onclick="setRetirementMode('reverse')" data-i18n="calcRequiredContrib">Calculate Required Contribution</button>
            </div>

            <!-- Forward Calculator (existing) -->
            <div id="retirementForward">
                <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 16px;">
                    <div class="form-group">
                        <label data-i18n="currentAge">Current Age</label>
                        <input type="number" id="retireCurrentAge" placeholder="e.g., 30">
                    </div>
                    <div class="form-group">
                        <label data-i18n="retirementAge">Retirement Age</label>
                        <input type="number" id="retireRetirementAge" placeholder="e.g., 65">
                    </div>
                    <div class="form-group">
                        <label data-i18n="currentSavings">Current Savings (€)</label>
                        <input type="number" step="0.01" id="retireCurrentSavings" placeholder="e.g., 10000">
                    </div>
                    <div class="form-group">
                        <label data-i18n="monthlyContribution">Monthly Contribution (€)</label>
                        <input type="number" step="0.01" id="retireMonthly" placeholder="e.g., 500">
                    </div>
                </div>
                <div class="form-group">
                    <label data-i18n="expectedReturn">Expected Annual Return (%)</label>
                    <input type="number" step="0.1" id="retireReturn" placeholder="e.g., 7" value="7" style="max-width: 200px;">
                </div>
                <button class="btn" onclick="calculateRetirement()" data-i18n="calcRetirement">Calculate Retirement</button>
            </div>

            <!-- Reverse Calculator (new) -->
            <div id="retirementReverse" style="display: none;">
                <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 16px;">
                    <div class="form-group">
                        <label data-i18n="currentAge">Current Age</label>
                        <input type="number" id="reverseCurrentAge" placeholder="e.g., 30">
                    </div>
                    <div class="form-group">
                        <label data-i18n="targetAge">Target Age</label>
                        <input type="number" id="reverseTargetAge" placeholder="e.g., 65">
                    </div>
                    <div class="form-group">
                        <label data-i18n="currentSavings">Current Savings (€)</label>
                        <input type="number" step="0.01" id="reverseCurrentSavings" placeholder="e.g., 10000">
                    </div>
                    <div class="form-group">
                        <label data-i18n="targetAmount">Target Amount (€)</label>
                        <input type="number" step="0.01" id="reverseTargetAmount" placeholder="e.g., 1000000">
                    </div>
                </div>
                <div class="form-group">
                    <label data-i18n="expectedReturn">Expected Annual Return (%)</label>
                    <input type="number" step="0.1" id="reverseReturn" placeholder="e.g., 7" value="7" style="max-width: 200px;">
                </div>
                <button class="btn" onclick="calculateRequiredContribution()" data-i18n="calcRequiredMonthly">Calculate Required Monthly Contribution</button>
            </div>

            <div id="retirementResult" style="margin-top: 20px;"></div>
        </div>

        <!-- Rebalancing (moved from dashboard for planning context) -->
        <div class="card">
            <h3 data-i18n="portfolioRebalancing">Portfolio Rebalancing</h3>
            <button class="btn" onclick="loadData()" data-i18n="calcRebalancing">Calculate Rebalancing Suggestions</button>
            <div id="rebalancing" style="margin-top: 16px;"></div>
        </div>

        <!-- Dutch Tax Tools -->
        <div class="card">
            <h3 data-i18n="dutchTaxTools">🇳🇱 Dutch Tax Tools</h3>

            <!-- Box 3 Calculator -->
            <div style="margin: 20px 0; padding: 20px; background: #1e2530; border-radius: 12px;">
                <h4 style="margin-bottom: 12px;" data-i18n="box3Title">Box 3 Vermogensrendementsheffing</h4>
                <p style="color: #a8b2c1; margin-bottom: 12px;" data-i18n="box3Desc">Wealth tax calculation based on deemed returns (2026 rates)</p>
                <button class="btn" onclick="loadBox3Calculator()" data-i18n="calcBox3">Calculate Box 3 Tax</button>
                <div id="box3Results" style="margin-top: 16px;"></div>
            </div>

            <!-- January 1st Snapshot -->
            <div style="margin: 20px 0; padding: 20px; background: #1e2530; border-radius: 12px;">
                <h4 style="margin-bottom: 12px;" data-i18n="jan1Snapshot">January 1st Wealth Snapshot</h4>
                <p style="color: #a8b2c1; margin-bottom: 12px;" data-i18n="jan1Desc">Create official Box 3 snapshot for tax reference date</p>
                <div class="form-group">
                    <label data-i18n="taxYear">Tax Year</label>
                    <select id="snapshotYear" style="max-width: 300px;">
                        <option value="2026">2026</option>
                        <option value="2025">2025</option>
                        <option value="2024">2024</option>
                    </select>
                </div>
                <button class="btn" onclick="createBox3Snapshot()" data-i18n="createSnapshot">Create Snapshot</button>
                <div id="snapshotResult" style="margin-top: 16px;"></div>
            </div>

            <!-- Dividend Withholding Tax -->
            <div style="margin: 20px 0; padding: 20px; background: #1e2530; border-radius: 12px;">
                <h4 style="margin-bottom: 12px;" data-i18n="divWithholdingTitle">Dividend Withholding Tax Summary</h4>
                <p style="color: #a8b2c1; margin-bottom: 12px;" data-i18n="divWithholdingDesc">Foreign withholding tax for tax credit calculation</p>
                <div class="form-group">
                    <label data-i18n="taxYear">Tax Year</label>
                    <select id="dividendTaxYear" style="max-width: 300px;">
                        <option value="2026">2026</option>
                        <option value="2025">2025</option>
                        <option value="2024">2024</option>
                    </select>
                </div>
                <button class="btn" onclick="loadDividendTaxSummary()" data-i18n="viewSummary">View Summary</button>
                <div id="dividendTaxSummary" style="margin-top: 16px;"></div>
            </div>

            <!-- Tax Reports -->
            <div style="margin: 20px 0; padding: 20px; background: #1e2530; border-radius: 12px;">
                <h4 style="margin-bottom: 12px;" data-i18n="exportTaxReports">📄 Export Tax Reports</h4>
                <div class="form-group">
                    <label data-i18n="selectTaxYear">Select Tax Year</label>
                    <select id="taxYear" style="max-width: 300px;">
                        <option value="2026">2026</option>
                        <option value="2025">2025</option>
                        <option value="2024">2024</option>
                        <option value="2023">2023</option>
                    </select>
                </div>
                <button class="btn" onclick="downloadTaxReport()" data-i18n="downloadTaxReport">Download Tax Report (CSV)</button>
            </div>
        </div>
    </div>

    <div class="view" id="settingsView">
        <div class="card">
            <h2 style="margin-bottom: 16px;" data-i18n="apiConnections">API Connections</h2>
            
            <div style="background: #1e2530; padding: 20px; border-radius: 12px; margin-bottom: 16px;">
                <div style="display: flex; justify-content: space-between; margin-bottom: 16px;">
                    <h3>Trading 212</h3>
                    <span id="t212Status" class="status-badge disconnected" data-i18n="notConnected">Not Connected</span>
                </div>

                <div class="form-group">
                    <label data-i18n="apiKeyId">API Key ID</label>
                    <input type="password" id="t212Key" data-i18n-placeholder="enterT212Key" placeholder="Enter Trading 212 API Key ID">
                </div>

                <div class="form-group">
                    <label data-i18n="apiSecret">API Secret</label>
                    <input type="password" id="t212Secret" data-i18n-placeholder="enterT212Secret" placeholder="Enter Trading 212 API Secret">
                </div>

                <button class="btn" onclick="connectT212()" data-i18n="connect">Connect</button>
                <button class="btn" onclick="disconnectT212()" id="disconnectT212" style="display:none; background:#ff3366;" data-i18n="disconnect">Disconnect</button>
                <button class="btn" onclick="backfillHistory()" id="backfillT212" style="display:none; background:#9500ff; margin-top:12px;" data-i18n="backfillHistoryBtn">Backfill History (API)</button>
                <button class="btn" onclick="openCSVImport()" id="csvImportT212" style="display:none; background:#0088ff; margin-top:12px;" data-i18n="importCsv">Import CSV</button>
            </div>

            <div style="background: #1e2530; padding: 20px; border-radius: 12px; margin-bottom: 16px;">
                <div style="display: flex; justify-content: space-between; margin-bottom: 16px;">
                    <h3>Bitvavo</h3>
                    <span id="bitvavoStatus" class="status-badge disconnected" data-i18n="notConnected">Not Connected</span>
                </div>

                <div class="form-group">
                    <label data-i18n="apiKey">API Key</label>
                    <input type="password" id="bitvavoKey" data-i18n-placeholder="enterBitvavoKey" placeholder="Enter Bitvavo API key">
                </div>
                <div class="form-group">
                    <label data-i18n="apiSecret">API Secret</label>
                    <input type="password" id="bitvavoSecret" data-i18n-placeholder="enterBitvavoSecret" placeholder="Enter Bitvavo API secret">
                </div>

                <button class="btn" onclick="connectBitvavo()" data-i18n="connect">Connect</button>
                <button class="btn" onclick="disconnectBitvavo()" id="disconnectBitvavo" style="display:none; background:#ff3366;" data-i18n="disconnect">Disconnect</button>
            </div>

            <button class="btn" onclick="syncAll()" style="width:100%; font-size:18px;">
                🚀 <span data-i18n="syncAll">Sync All Platforms</span>
            </button>
        </div>
    </div>


    <!-- Add Dividend Modal -->
    <div class="modal" id="addDividendModal">
        <div class="modal-content">
            <h2 style="margin-bottom: 20px;" data-i18n="addDividendPayment">Add Dividend Payment</h2>
            <div class="form-group">
                <label data-i18n="asset">Asset</label>
                <select id="dividendAsset"></select>
            </div>
            <div class="form-group">
                <label data-i18n="amountPerShare">Amount Per Share (€)</label>
                <input type="number" step="0.0001" id="dividendAmountPerShare" placeholder="e.g., 0.50">
            </div>
            <div class="form-group">
                <label data-i18n="paymentDate">Payment Date</label>
                <input type="date" id="dividendPaymentDate">
            </div>
            <div class="form-group">
                <label data-i18n="exDividendDate">Ex-Dividend Date (optional)</label>
                <input type="date" id="dividendExDate">
            </div>
            <div class="form-group">
                <label data-i18n="sourceCountry">Source Country</label>
                <select id="dividendCountry">
                    <option value="NL">Netherlands (NL)</option>
                    <option value="US">United States (US)</option>
                    <option value="DE">Germany (DE)</option>
                    <option value="FR">France (FR)</option>
                    <option value="UK">United Kingdom (UK)</option>
                    <option value="IE">Ireland (IE)</option>
                    <option value="CH">Switzerland (CH)</option>
                    <option value="OTHER">Other</option>
                </select>
                <small style="color: #a8b2c1; display: block; margin-top: 4px;" data-i18n="countryHint">Country where the dividend originated (for tax purposes)</small>
            </div>
            <div class="form-group">
                <label data-i18n="withholdingTaxRate">Withholding Tax Rate (%)</label>
                <input type="number" step="0.1" id="dividendWithholdingRate" placeholder="e.g., 15.0 for US dividends" value="0">
                <small style="color: #a8b2c1; display: block; margin-top: 4px;" data-i18n="withholdingHint">Tax rate withheld at source (e.g., 15% for US, 26.375% for Germany)</small>
            </div>
            <div class="form-group">
                <label data-i18n="notesOptional">Notes (optional)</label>
                <input type="text" id="dividendNotes" placeholder="e.g., Q4 2025 dividend">
            </div>
            <div style="display: flex; gap: 12px; margin-top: 20px;">
                <button class="btn" onclick="saveDividend()" style="flex: 1;" data-i18n="saveDividend">💾 Save Dividend</button>
                <button class="btn" onclick="closeModal('addDividendModal')" style="flex: 1; background: #2a3441;" data-i18n="cancel">Cancel</button>
            </div>
        </div>
    </div>

    <!-- Add Asset Modal -->
    <div class="modal" id="addAssetModal">
        <div class="modal-content">
            <h2 style="margin-bottom: 20px;" data-i18n="addNewAsset">Add New Asset</h2>
            <div class="form-group">
                <label data-i18n="name">Name *</label>
                <input type="text" id="assetName" placeholder="e.g., Apple Inc." required>
            </div>
            <div class="form-group">
                <label data-i18n="symbolTicker">Symbol / Ticker *</label>
                <input type="text" id="assetSymbol" placeholder="e.g., AAPL" required>
                <small style="color: #a8b2c1; display: block; margin-top: 4px;" data-i18n="tickerHint">The ticker symbol for stocks/ETFs or crypto code</small>
            </div>
            <div class="form-group">
                <label data-i18n="type">Type *</label>
                <select id="assetType" onchange="togglePhysicalMetalFields()">
                    <option value="Stock" data-i18n="stock">Stock</option>
                    <option value="ETF">ETF</option>
                    <option value="Crypto">Crypto</option>
                    <option value="Commodity" data-i18n="commodityEtf">Commodity (ETF/ETC)</option>
                    <option value="Physical Metal" data-i18n="physicalMetal">Physical Metal (Gold/Silver)</option>
                </select>
            </div>

            <!-- Standard fields for stocks/ETFs/crypto -->
            <div id="standardFields">
                <div class="form-group">
                    <label data-i18n="numberOfUnits">Number of Units *</label>
                    <input type="number" step="0.00001" id="assetAmount" placeholder="e.g., 10">
                    <small style="color: #a8b2c1; display: block; margin-top: 4px;" data-i18n="unitsHint">How many shares/coins you own (e.g., 10 shares)</small>
                </div>
                <div class="form-group">
                    <label data-i18n="totalCurrentValue">Total Current Value (€) *</label>
                    <input type="number" step="0.01" id="assetValue" placeholder="e.g., 1500">
                    <small style="color: #a8b2c1; display: block; margin-top: 4px;" data-i18n="valueHint">Total worth of ALL your units right now (e.g., 10 shares × €150 = €1500)</small>
                </div>
            </div>

            <!-- Physical metal fields (weight-based) -->
            <div id="physicalMetalFields" style="display: none;">
                <div class="form-group">
                    <label data-i18n="metalType">Metal Type *</label>
                    <select id="metalType">
                        <option value="GOLD" data-i18n="gold">Gold</option>
                        <option value="SILVER" data-i18n="silver">Silver</option>
                        <option value="PLATINUM" data-i18n="platinum">Platinum</option>
                        <option value="PALLADIUM" data-i18n="palladium">Palladium</option>
                    </select>
                </div>
                <div class="form-group">
                    <label data-i18n="weight">Weight *</label>
                    <input type="number" step="0.01" id="metalWeight" placeholder="e.g., 100">
                </div>
                <div class="form-group">
                    <label data-i18n="weightUnit">Weight Unit *</label>
                    <select id="metalWeightUnit">
                        <option value="grams" data-i18n="grams">Grams</option>
                        <option value="oz" data-i18n="troyOunces">Troy Ounces (oz)</option>
                        <option value="kg" data-i18n="kilograms">Kilograms</option>
                    </select>
                </div>
                <div class="form-group">
                    <label data-i18n="purity">Purity (%) *</label>
                    <input type="number" step="0.01" id="metalPurity" value="99.99" placeholder="e.g., 99.99">
                    <small style="color: #a8b2c1; display: block; margin-top: 4px;" data-i18n="purityHint">Purity of the metal (e.g., 99.99% for pure gold, 92.5% for sterling silver)</small>
                </div>
                <div class="form-group">
                    <label data-i18n="currentValueAuto">Current Value (€) - Auto-calculated</label>
                    <input type="number" step="0.01" id="metalValue" placeholder="Will be calculated" readonly>
                    <button type="button" class="btn" onclick="calculateMetalValue()" style="margin-top: 8px;" data-i18n="calculateValue">Calculate Value</button>
                </div>
            </div>
            <div class="form-group">
                <label data-i18n="totalPurchasePrice">Total Purchase Price (€)</label>
                <input type="number" step="0.01" id="assetPurchase" placeholder="e.g., 1200" value="0">
                <small style="color: #a8b2c1; display: block; margin-top: 4px;" data-i18n="purchaseHint">Total you paid for ALL units (used to calculate gain/loss)</small>
            </div>
            <div class="form-group">
                <label data-i18n="notesOptional">Notes (optional)</label>
                <textarea id="assetNotes" placeholder="e.g., Bought via Trading 212" rows="4" style="resize: vertical; font-family: inherit;"></textarea>
            </div>
            <div style="display: flex; gap: 12px; margin-top: 20px;">
                <button class="btn" onclick="saveAsset()" style="flex: 1;" data-i18n="saveAsset">💾 Save Asset</button>
                <button class="btn" onclick="closeModal('addAssetModal')" style="flex: 1; background: #2a3441;" data-i18n="cancel">Cancel</button>
            </div>
        </div>
    </div>

    <!-- Edit Asset Modal -->
    <div class="modal" id="editAssetModal">
        <div class="modal-content">
            <h2 style="margin-bottom: 20px;" data-i18n="editAsset">Edit Asset</h2>
            <input type="hidden" id="editAssetId">
            <div class="form-group">
                <label data-i18n="name">Name *</label>
                <input type="text" id="editAssetName" required>
            </div>
            <div class="form-group">
                <label data-i18n="symbolTicker">Symbol / Ticker *</label>
                <input type="text" id="editAssetSymbol" required>
                <small style="color: #a8b2c1; display: block; margin-top: 4px;" data-i18n="tickerHint">The ticker symbol for stocks/ETFs or crypto code</small>
            </div>
            <div class="form-group">
                <label data-i18n="type">Type *</label>
                <select id="editAssetType">
                    <option value="Stock" data-i18n="stock">Stock</option>
                    <option value="ETF">ETF</option>
                    <option value="Crypto">Crypto</option>
                    <option value="Commodity" data-i18n="commodities">Commodity</option>
                </select>
            </div>
            <div class="form-group">
                <label data-i18n="numberOfUnits">Number of Units *</label>
                <input type="number" step="0.00001" id="editAssetAmount" required>
                <small style="color: #a8b2c1; display: block; margin-top: 4px;" data-i18n="unitsHintShort">How many shares/coins you own</small>
            </div>
            <div class="form-group">
                <label data-i18n="totalCurrentValue">Total Current Value (€) *</label>
                <input type="text" id="editAssetValue" required>
                <small style="color: #a8b2c1; display: block; margin-top: 4px;" data-i18n="valueHintShort">Total worth of ALL your units right now</small>
            </div>
            <div class="form-group">
                <label data-i18n="totalPurchasePrice">Total Purchase Price (€)</label>
                <input type="text" id="editAssetPurchase">
                <small style="color: #a8b2c1; display: block; margin-top: 4px;" data-i18n="purchaseHintShort">Total you paid for ALL units</small>
            </div>
            <div class="form-group">
                <label data-i18n="notesOptional">Notes (optional)</label>
                <textarea id="editAssetNotes" rows="4" style="resize: vertical; font-family: inherit;"></textarea>
            </div>
            <div style="display: flex; gap: 12px; margin-top: 20px;">
                <button class="btn" onclick="updateAsset()" style="flex: 1;" data-i18n="update">💾 Update</button>
                <button class="btn" onclick="closeModal('editAssetModal')" style="flex: 1; background: #2a3441;" data-i18n="cancel">Cancel</button>
            </div>
        </div>
    </div>

    <!-- Add Alert Modal -->
    <div class="modal" id="addAlertModal">
        <div class="modal-content">
            <h2 style="margin-bottom: 20px;" data-i18n="addPriceAlert">Add Price Alert</h2>
            <div class="form-group">
                <label data-i18n="asset">Asset</label>
                <select id="alertAsset"></select>
            </div>
            <div class="form-group">
                <label data-i18n="targetPrice">Target Price (€)</label>
                <input type="number" step="0.01" id="alertPrice" placeholder="e.g., 50000">
            </div>
            <div class="form-group">
                <label data-i18n="condition">Condition</label>
                <select id="alertCondition">
                    <option value="above" data-i18n="priceGoesAbove">Price goes above target</option>
                    <option value="below" data-i18n="priceGoesBelow">Price goes below target</option>
                </select>
            </div>
            <div style="display: flex; gap: 12px; margin-top: 20px;">
                <button class="btn" onclick="saveAlert()" style="flex: 1;" data-i18n="createAlert">Create Alert</button>
                <button class="btn" onclick="closeModal('addAlertModal')" style="flex: 1; background: #2a3441;" data-i18n="cancel">Cancel</button>
            </div>
        </div>
    </div>

    <!-- Add Transaction Modal -->
    <div class="modal" id="addTransactionModal">
        <div class="modal-content">
            <h2 data-i18n="addTransactionTitle">Add Transaction</h2>
            <div class="form-group">
                <label data-i18n="type">Type *</label>
                <select id="transactionType">
                    <option value="buy" data-i18n="buy">Buy</option>
                    <option value="sell" data-i18n="sell">Sell</option>
                    <option value="dividend" data-i18n="dividend">Dividend</option>
                    <option value="fee" data-i18n="fee">Fee</option>
                    <option value="deposit" data-i18n="deposit">Deposit</option>
                    <option value="withdrawal" data-i18n="withdrawal">Withdrawal</option>
                </select>
            </div>
            <div class="form-group">
                <label data-i18n="assetOptional">Asset (optional for cash transactions)</label>
                <select id="transactionAsset">
                    <option value="" data-i18n="cashTransaction">-- Cash Transaction --</option>
                </select>
            </div>
            <div class="form-group">
                <label data-i18n="date">Date *</label>
                <input type="date" id="transactionDate" required>
            </div>
            <div class="form-group">
                <label data-i18n="quantity">Quantity</label>
                <input type="number" step="0.00001" id="transactionQuantity" data-i18n-placeholder="numberOfUnitsPlaceholder" placeholder="Number of units">
            </div>
            <div class="form-group">
                <label data-i18n="pricePerUnit">Price per Unit (€)</label>
                <input type="number" step="0.01" id="transactionPrice" data-i18n-placeholder="pricePerUnitPlaceholder" placeholder="Price per unit">
            </div>
            <div class="form-group">
                <label data-i18n="totalValueRequired">Total Value (€) *</label>
                <input type="number" step="0.01" id="transactionTotal" required>
            </div>
            <div class="form-group">
                <label data-i18n="fees">Fees (€)</label>
                <input type="number" step="0.01" id="transactionFees" value="0">
            </div>
            <div class="form-group">
                <label data-i18n="notes">Notes</label>
                <input type="text" id="transactionNotes" data-i18n-placeholder="optionalNotes" placeholder="Optional notes">
            </div>
            <div style="display: flex; gap: 12px; margin-top: 20px;">
                <button class="btn" onclick="saveTransaction()" style="flex: 1;" data-i18n="save">Save</button>
                <button class="btn" onclick="closeModal('addTransactionModal')" style="flex: 1; background: #2a3441;" data-i18n="cancel">Cancel</button>
            </div>
        </div>
    </div>

    <!-- Add Goal Modal -->
    <div class="modal" id="addGoalModal">
        <div class="modal-content">
            <h2 data-i18n="createFinancialGoal">Create Financial Goal</h2>
            <div class="form-group">
                <label data-i18n="goalName">Goal Name *</label>
                <input type="text" id="goalName" placeholder="e.g., Reach €50,000 net worth">
            </div>
            <div class="form-group">
                <label data-i18n="targetAmount">Target Amount (€) *</label>
                <input type="number" step="0.01" id="goalAmount" placeholder="e.g., 50000">
            </div>
            <div class="form-group">
                <label data-i18n="targetDate">Target Date (optional)</label>
                <input type="date" id="goalDate">
            </div>
            <div style="display: flex; gap: 12px; margin-top: 20px;">
                <button class="btn" onclick="saveGoal()" style="flex: 1;" data-i18n="createGoal">Create Goal</button>
                <button class="btn" onclick="closeModal('addGoalModal')" style="flex: 1; background: #2a3441;" data-i18n="cancel">Cancel</button>
            </div>
        </div>
    </div>

    <!-- Edit Goal Modal -->
    <div class="modal" id="editGoalModal">
        <div class="modal-content">
            <h2 data-i18n="editGoalTitle">Edit Goal</h2>
            <input type="hidden" id="editGoalId">
            <div class="form-group">
                <label data-i18n="goalName">Goal Name *</label>
                <input type="text" id="editGoalName">
            </div>
            <div class="form-group">
                <label data-i18n="targetAmount">Target Amount (€) *</label>
                <input type="number" step="0.01" id="editGoalAmount">
            </div>
            <div class="form-group">
                <label data-i18n="targetDate">Target Date (optional)</label>
                <input type="date" id="editGoalDate">
            </div>
            <div style="display: flex; gap: 12px; margin-top: 20px;">
                <button class="btn" onclick="updateGoal()" style="flex: 1;" data-i18n="update">Update</button>
                <button class="btn" onclick="closeModal('editGoalModal')" style="flex: 1; background: #2a3441;" data-i18n="cancel">Cancel</button>
            </div>
        </div>
    </div>

    <script>
        // Register Chart.js datalabels plugin for pie charts
        Chart.register(ChartDataLabels);
        // Disable datalabels globally - only enable for specific pie charts
        Chart.defaults.plugins.datalabels.display = false;

        // =====================================================
        // Translation System
        // =====================================================
        let currentLang = localStorage.getItem('appLanguage') || 'nl';

        const translations = {
            // Header & Tabs
            btnUpdateAll: { en: 'Update All', nl: 'Alles Bijwerken' },
            btnRefresh: { en: 'Refresh', nl: 'Vernieuwen' },
            tabDashboard: { en: 'Dashboard', nl: 'Dashboard' },
            tabCharts: { en: 'Charts & History', nl: 'Grafieken & Geschiedenis' },
            tabDividends: { en: 'Income & Dividends', nl: 'Inkomen & Dividend' },
            tabTransactions: { en: 'Transactions', nl: 'Transacties' },
            tabPlanning: { en: 'Goals & Planning', nl: 'Doelen & Planning' },
            tabAlerts: { en: 'Alerts', nl: 'Meldingen' },
            tabSettings: { en: 'Settings', nl: 'Instellingen' },

            // Dashboard - General
            totalPortfolioValue: { en: 'Total Portfolio Value', nl: 'Totale Portefeuillewaarde' },
            loading: { en: 'Loading...', nl: 'Laden...' },
            loadingAssets: { en: 'Loading assets...', nl: 'Assets laden...' },
            loadingAlerts: { en: 'Loading alerts...', nl: 'Meldingen laden...' },
            loadingGoals: { en: 'Loading goals...', nl: 'Doelen laden...' },
            loadingTransactions: { en: 'Loading transactions...', nl: 'Transacties laden...' },
            loadingRealizedGains: { en: 'Loading realized gains...', nl: 'Gerealiseerde winsten laden...' },

            // Return Analysis
            returnAnalysis: { en: 'Return Analysis', nl: 'Rendementsanalyse' },
            returnAnalysisTooltip: { en: "Summary of your portfolio's financial performance. Total Gain shows profit/loss in euros. ROI (Return on Investment) shows the percentage gain/loss. Annualized Return estimates yearly performance. Total Invested is how much you've invested.", nl: "Samenvatting van de financiële prestaties van je portefeuille. Totale winst toont winst/verlies in euro's. ROI toont het percentage winst/verlies. Jaarlijks rendement schat de jaarlijkse prestatie. Totaal geïnvesteerd is hoeveel je hebt geïnvesteerd." },
            totalGain: { en: 'Total Gain', nl: 'Totale Winst' },
            profitLossEuros: { en: 'Profit/Loss in euros', nl: 'Winst/Verlies in euro\\'s' },
            roi: { en: 'ROI', nl: 'ROI' },
            returnOnInvestment: { en: 'Return on Investment', nl: 'Rendement op Investering' },
            annualizedReturn: { en: 'Annualized Return', nl: 'Jaarlijks Rendement' },
            estimatedYearlyPerf: { en: 'Estimated yearly performance', nl: 'Geschat jaarlijks rendement' },
            totalInvested: { en: 'Total Invested', nl: 'Totaal Geïnvesteerd' },
            amountInvested: { en: 'Amount invested', nl: 'Geïnvesteerd bedrag' },

            // Risk Metrics
            riskMetrics: { en: 'Risk Metrics', nl: 'Risico Indicatoren' },
            riskMetricsTooltip: { en: 'Measures of portfolio risk and volatility. Sharpe Ratio shows risk-adjusted returns (higher is better). Beta measures correlation with the market. Volatility shows price fluctuation. Max Drawdown is the largest peak-to-trough decline. VaR estimates potential daily loss at 95% confidence.', nl: 'Maatstaven voor portefeuillerisico en volatiliteit. Sharpe Ratio toont risico-gecorrigeerd rendement (hoger is beter). Beta meet de correlatie met de markt. Volatiliteit toont prijsschommelingen. Max Drawdown is de grootste piek-tot-dal daling. VaR schat het potentiële dagelijkse verlies bij 95% betrouwbaarheid.' },
            sharpeRatio: { en: 'Sharpe Ratio', nl: 'Sharpe Ratio' },
            beta: { en: 'Beta', nl: 'Beta' },
            volatility: { en: 'Volatility', nl: 'Volatiliteit' },
            maxDrawdown: { en: 'Max Drawdown', nl: 'Max. Daling' },
            valueAtRisk: { en: 'Value at Risk (95%)', nl: 'Waarde op Risico (95%)' },
            dailyVaR: { en: 'Daily VaR', nl: 'Dagelijks VaR' },
            riskRating: { en: 'Risk Rating', nl: 'Risicobeoordeling' },

            // Benchmark Comparison
            benchmarkComparison: { en: 'Benchmark Comparison', nl: 'Benchmark Vergelijking' },
            benchmarkTooltip: { en: 'Compare your portfolio performance against market indices like the S&P 500. Alpha shows how much you outperformed (positive) or underperformed (negative) the benchmark. Select different time periods to see how your returns compare over various timeframes.', nl: 'Vergelijk de prestaties van je portefeuille met marktindices zoals de S&P 500. Alpha toont hoeveel je beter (positief) of slechter (negatief) presteerde dan de benchmark. Selecteer verschillende periodes om je rendement te vergelijken.' },
            benchmark: { en: 'Benchmark', nl: 'Benchmark' },
            timePeriod: { en: 'Time Period', nl: 'Tijdsperiode' },
            oneDay: { en: '1 Day', nl: '1 Dag' },
            oneWeek: { en: '1 Week', nl: '1 Week' },
            oneMonth: { en: '1 Month', nl: '1 Maand' },
            threeMonths: { en: '3 Months', nl: '3 Maanden' },
            oneYear: { en: '1 Year', nl: '1 Jaar' },
            allTime: { en: 'All Time', nl: 'Alles' },
            portfolioGrowth: { en: 'Portfolio Growth', nl: 'Portefeuille Groei' },
            valueChangeOverPeriod: { en: 'Value change over period', nl: 'Waardeverandering over periode' },
            indexChangeOverPeriod: { en: 'Index change over period', nl: 'Indexverandering over periode' },
            alpha: { en: 'Alpha', nl: 'Alpha' },
            beatingBenchmark: { en: 'Beating benchmark!', nl: 'Beter dan benchmark!' },
            underperforming: { en: 'Underperforming', nl: 'Onderprestatie' },
            performanceComparison: { en: 'Performance comparison', nl: 'Prestatievergelijking' },
            tradingDays: { en: 'trading days', nl: 'handelsdagen' },
            benchmarkNote: { en: 'Note: Portfolio Growth measures how your total portfolio value changed over the selected period. This differs from ROI, which measures gain relative to what you originally invested.', nl: 'Let op: Portefeuille Groei meet hoe je totale portefeuillewaarde is veranderd over de geselecteerde periode. Dit verschilt van ROI, dat de winst meet ten opzichte van je oorspronkelijke investering.' },

            // Assets
            yourAssets: { en: 'Your Assets', nl: 'Jouw Assets' },
            assetsTooltip: { en: 'All assets in your portfolio including stocks, ETFs, crypto, and commodities. Assets synced from Trading212 or Bitvavo update automatically every 5 minutes. Click on any asset to view details, edit, or delete it.', nl: 'Alle assets in je portefeuille inclusief aandelen, ETF\\'s, crypto en grondstoffen. Assets gesynchroniseerd via Trading212 of Bitvavo worden automatisch elke 5 minuten bijgewerkt. Klik op een asset voor details, bewerken of verwijderen.' },
            addAsset: { en: '+ Add Asset', nl: '+ Asset Toevoegen' },
            searchAssets: { en: 'Search assets...', nl: 'Zoek assets...' },
            units: { en: 'units', nl: 'eenheden' },
            portfolioBalanced: { en: 'Portfolio is balanced!', nl: 'Portefeuille is in balans!' },
            buy: { en: 'Buy', nl: 'Kopen' },
            sell: { en: 'Sell', nl: 'Verkopen' },
            edit: { en: 'Edit', nl: 'Bewerken' },
            deleteLabel: { en: 'Delete', nl: 'Verwijderen' },
            cash: { en: 'Cash', nl: 'Contant' },
            delete_: { en: 'Delete', nl: 'Verwijderen' },

            // Charts tab
            portfolioGrowthByType: { en: 'Portfolio Growth by Asset Type', nl: 'Portefeuille Groei per Asset Type' },
            chartsTooltip: { en: 'Visualizes how each asset category (ETFs, Crypto, Commodities, Stocks) has performed over time. Select different time periods to see short-term or long-term trends. Charts show the euro value of each asset type at different points in time.', nl: 'Visualiseert hoe elke asset categorie (ETF\\'s, Crypto, Grondstoffen, Aandelen) in de loop der tijd heeft gepresteerd. Selecteer verschillende periodes om korte- of langetermijntrends te zien. Grafieken tonen de eurowaarde van elk asset type op verschillende momenten.' },
            day: { en: 'Day', nl: 'Dag' },
            week: { en: 'Week', nl: 'Week' },
            month: { en: 'Month', nl: 'Maand' },
            year: { en: 'Year', nl: 'Jaar' },
            noPortfolioHistory: { en: 'No portfolio history available yet.', nl: 'Nog geen portefeuille historie beschikbaar.' },
            historyCollected: { en: 'History will be collected as prices update.', nl: 'Historie wordt verzameld wanneer prijzen worden bijgewerkt.' },
            totalPortfolio: { en: 'Total Portfolio', nl: 'Totale Portefeuille' },
            etfs: { en: 'ETFs', nl: 'ETF\\'s' },
            crypto: { en: 'Crypto', nl: 'Crypto' },
            stocks: { en: 'Stocks', nl: 'Aandelen' },
            commodities: { en: 'Commodities', nl: 'Grondstoffen' },

            // Allocation
            portfolioAllocation: { en: 'Portfolio Allocation', nl: 'Portefeuille Verdeling' },
            allocationTooltip: { en: 'Shows how your portfolio is distributed across different asset types, regions, and sectors. Diversification helps reduce risk by spreading investments across multiple categories. The pie charts display the percentage allocation of your total portfolio value.', nl: 'Toont hoe je portefeuille is verdeeld over verschillende asset types, regio\\'s en sectoren. Diversificatie helpt risico te verlagen door investeringen te spreiden over meerdere categorieën. De taartdiagrammen tonen het percentage verdeling van je totale portefeuillewaarde.' },
            byAssetType: { en: 'By Asset Type', nl: 'Per Asset Type' },
            bySector: { en: 'By Sector', nl: 'Per Sector' },
            byGeography: { en: 'By Geography', nl: 'Per Regio' },
            concentrationRating: { en: 'Concentration Rating:', nl: 'Concentratie Beoordeling:' },

            // Dividends tab
            incomeDividends: { en: 'Income & Dividends', nl: 'Inkomen & Dividend' },
            annualIncome: { en: 'Annual Income', nl: 'Jaarlijks Inkomen' },
            monthlyAverage: { en: 'Monthly Average', nl: 'Maandelijks Gemiddelde' },
            portfolioYield: { en: 'Portfolio Yield', nl: 'Portefeuille Rendement' },
            growthRate: { en: 'Growth Rate', nl: 'Groeipercentage' },
            dividendCalendar: { en: 'Dividend Calendar', nl: 'Dividend Kalender' },

            // Transactions tab
            realizedGainsLosses: { en: 'Realized Gains & Losses', nl: 'Gerealiseerde Winsten & Verliezen' },
            realizedTooltip: { en: 'Shows profit or loss from assets you have sold. Calculated as (Sell Price - Average Purchase Price) × Quantity Sold. Only includes completed sell transactions.', nl: 'Toont winst of verlies van assets die je hebt verkocht. Berekend als (Verkoopprijs - Gemiddelde Aankoopprijs) × Verkochte Hoeveelheid. Bevat alleen voltooide verkooptransacties.' },
            totalRealizedGainLoss: { en: 'Total Realized Gain/Loss', nl: 'Totaal Gerealiseerde Winst/Verlies' },
            totalSold: { en: 'Total Sold', nl: 'Totaal Verkocht' },
            numberOfSales: { en: 'Number of Sales', nl: 'Aantal Verkopen' },
            transactionHistory: { en: 'Transaction History', nl: 'Transactie Geschiedenis' },
            addTransaction: { en: '+ Add Transaction', nl: '+ Transactie Toevoegen' },
            noTransactions: { en: 'No transactions recorded yet.', nl: 'Nog geen transacties vastgelegd.' },
            noRealizedGains: { en: 'No realized gains/losses yet. Sell transactions will appear here.', nl: 'Nog geen gerealiseerde winsten/verliezen. Verkooptransacties verschijnen hier.' },
            avgBuyPrice: { en: 'Avg buy price', nl: 'Gem. aankoopprijs' },
            soldAt: { en: 'Sold at', nl: 'Verkocht voor' },
            qty: { en: 'qty', nl: 'stuks' },

            // Goals & Planning tab
            financialGoals: { en: 'Financial Goals', nl: 'Financiële Doelen' },
            addGoal: { en: '+ Add Goal', nl: '+ Doel Toevoegen' },
            retirementCalculator: { en: 'Retirement Calculator', nl: 'Pensioen Calculator' },
            calcFutureValue: { en: 'Calculate Future Value', nl: 'Bereken Toekomstige Waarde' },
            calcRequiredContrib: { en: 'Calculate Required Contribution', nl: 'Bereken Benodigde Inleg' },
            currentAge: { en: 'Current Age', nl: 'Huidige Leeftijd' },
            retirementAge: { en: 'Retirement Age', nl: 'Pensioenleeftijd' },
            targetAge: { en: 'Target Age', nl: 'Doelleeftijd' },
            currentSavings: { en: 'Current Savings (€)', nl: 'Huidig Spaargeld (€)' },
            monthlyContribution: { en: 'Monthly Contribution (€)', nl: 'Maandelijkse Inleg (€)' },
            targetAmount: { en: 'Target Amount (€)', nl: 'Doelbedrag (€)' },
            expectedReturn: { en: 'Expected Annual Return (%)', nl: 'Verwacht Jaarlijks Rendement (%)' },
            calcRetirement: { en: 'Calculate Retirement', nl: 'Bereken Pensioen' },
            calcRequiredMonthly: { en: 'Calculate Required Monthly Contribution', nl: 'Bereken Benodigde Maandelijkse Inleg' },
            projectedSavings: { en: 'Projected Savings at Retirement', nl: 'Verwacht Spaargeld bij Pensioen' },
            totalContributions: { en: 'Total contributions', nl: 'Totale inleg' },
            growthFromCurrent: { en: 'Growth from current savings', nl: 'Groei van huidig spaargeld' },
            growthFromContrib: { en: 'Growth from contributions', nl: 'Groei van inleg' },
            requiredMonthly: { en: 'Required Monthly Contribution', nl: 'Benodigde Maandelijkse Inleg' },
            perMonth: { en: '/month', nl: '/maand' },
            targetAmountLabel: { en: 'Target amount', nl: 'Doelbedrag' },
            currentWillGrowTo: { en: 'Current savings will grow to', nl: 'Huidig spaargeld groeit naar' },
            amountFromContrib: { en: 'Amount needed from contributions', nl: 'Benodigd bedrag via inleg' },
            totalYouWillContrib: { en: 'Total you will contribute', nl: 'Totaal dat je inlegt' },
            portfolioRebalancing: { en: 'Portfolio Rebalancing', nl: 'Portefeuille Herbalancering' },
            calcRebalancing: { en: 'Calculate Rebalancing Suggestions', nl: 'Bereken Herbalancering Suggesties' },

            // Dutch Tax Tools
            dutchTaxTools: { en: 'Dutch Tax Tools', nl: 'Nederlandse Belasting Tools' },
            box3Title: { en: 'Box 3 Vermogensrendementsheffing', nl: 'Box 3 Vermogensrendementsheffing' },
            box3Desc: { en: 'Wealth tax calculation based on deemed returns (2026 rates)', nl: 'Vermogensbelasting berekening op basis van forfaitair rendement (2026 tarieven)' },
            calcBox3: { en: 'Calculate Box 3 Tax', nl: 'Bereken Box 3 Belasting' },
            jan1Snapshot: { en: 'January 1st Wealth Snapshot', nl: '1 Januari Vermogensopname' },
            jan1Desc: { en: 'Create official Box 3 snapshot for tax reference date', nl: 'Maak officiële Box 3 opname aan voor fiscale peildatum' },
            taxYear: { en: 'Tax Year', nl: 'Belastingjaar' },
            createSnapshot: { en: 'Create Snapshot', nl: 'Opname Maken' },
            divWithholdingTitle: { en: 'Dividend Withholding Tax Summary', nl: 'Samenvatting Dividendbelasting' },
            divWithholdingDesc: { en: 'Foreign withholding tax for tax credit calculation', nl: 'Buitenlandse bronbelasting voor berekening belastingkrediet' },
            viewSummary: { en: 'View Summary', nl: 'Bekijk Samenvatting' },
            exportTaxReports: { en: 'Export Tax Reports', nl: 'Exporteer Belastingaangiften' },
            selectTaxYear: { en: 'Select Tax Year', nl: 'Selecteer Belastingjaar' },
            downloadTaxReport: { en: 'Download Tax Report (CSV)', nl: 'Download Belastingaangifte (CSV)' },
            goalProgress: { en: 'of target', nl: 'van doel' },
            goalTarget: { en: 'Target', nl: 'Doel' },
            percentComplete: { en: 'complete', nl: 'voltooid' },
            deleteThisGoal: { en: 'Delete this goal?', nl: 'Dit doel verwijderen?' },
            goalDeleted: { en: 'Goal deleted', nl: 'Doel verwijderd' },
            editGoalTitle: { en: 'Edit Goal', nl: 'Doel Bewerken' },
            editGoal: { en: 'Edit', nl: 'Bewerken' },
            goalUpdated: { en: 'Goal updated!', nl: 'Doel bijgewerkt!' },
            deleteGoal: { en: 'Delete Goal', nl: 'Doel Verwijderen' },
            noGoals: { en: 'No goals set yet. Create a goal to track your progress!', nl: 'Nog geen doelen ingesteld. Maak een doel om je voortgang bij te houden!' },

            // Alerts tab
            priceAlerts: { en: 'Price Alerts', nl: 'Prijsmeldingen' },
            addAlert: { en: '+ Add Alert', nl: '+ Melding Toevoegen' },
            noAlerts: { en: 'No alerts set. Create an alert to get notified when an asset reaches your target price!', nl: 'Geen meldingen ingesteld. Maak een melding aan om op de hoogte te worden gebracht wanneer een asset je doelprijs bereikt!' },
            alertWhenAbove: { en: 'Alert when price goes above', nl: 'Melding wanneer prijs boven' },
            alertWhenBelow: { en: 'Alert when price goes below', nl: 'Melding wanneer prijs onder' },
            triggered: { en: 'TRIGGERED!', nl: 'GEACTIVEERD!' },
            deleteAlert: { en: 'Delete', nl: 'Verwijderen' },

            // Settings tab
            apiConnections: { en: 'API Connections', nl: 'API Verbindingen' },
            apiKeyId: { en: 'API Key ID', nl: 'API Sleutel ID' },
            apiSecret: { en: 'API Secret', nl: 'API Geheim' },
            apiKey: { en: 'API Key', nl: 'API Sleutel' },
            connect: { en: 'Connect', nl: 'Verbinden' },
            disconnect: { en: 'Disconnect', nl: 'Ontkoppelen' },
            notConnected: { en: 'Not Connected', nl: 'Niet Verbonden' },
            connected: { en: 'Connected', nl: 'Verbonden' },
            backfillHistoryBtn: { en: 'Backfill History (API)', nl: 'Historie Aanvullen (API)' },
            importCsv: { en: 'Import CSV', nl: 'CSV Importeren' },
            syncAll: { en: 'Sync All Platforms', nl: 'Alle Platformen Synchroniseren' },
            enterT212Key: { en: 'Enter Trading 212 API Key ID', nl: 'Voer Trading 212 API Sleutel ID in' },
            enterT212Secret: { en: 'Enter Trading 212 API Secret', nl: 'Voer Trading 212 API Geheim in' },
            enterBitvavoKey: { en: 'Enter Bitvavo API key', nl: 'Voer Bitvavo API sleutel in' },
            enterBitvavoSecret: { en: 'Enter Bitvavo API secret', nl: 'Voer Bitvavo API geheim in' },

            // Modals - Add Asset
            addNewAsset: { en: 'Add New Asset', nl: 'Nieuw Asset Toevoegen' },
            name: { en: 'Name *', nl: 'Naam *' },
            symbolTicker: { en: 'Symbol / Ticker *', nl: 'Symbool / Ticker *' },
            tickerHint: { en: 'The ticker symbol for stocks/ETFs or crypto code', nl: 'Het tickersymbool voor aandelen/ETF\\'s of cryptocode' },
            type: { en: 'Type *', nl: 'Type *' },
            stock: { en: 'Stock', nl: 'Aandeel' },
            commodityEtf: { en: 'Commodity (ETF/ETC)', nl: 'Grondstof (ETF/ETC)' },
            physicalMetal: { en: 'Physical Metal (Gold/Silver)', nl: 'Fysiek Metaal (Goud/Zilver)' },
            numberOfUnits: { en: 'Number of Units *', nl: 'Aantal Eenheden *' },
            unitsHint: { en: 'How many shares/coins you own (e.g., 10 shares)', nl: 'Hoeveel aandelen/munten je bezit (bijv. 10 aandelen)' },
            unitsHintShort: { en: 'How many shares/coins you own', nl: 'Hoeveel aandelen/munten je bezit' },
            totalCurrentValue: { en: 'Total Current Value (€) *', nl: 'Totale Huidige Waarde (€) *' },
            valueHint: { en: 'Total worth of ALL your units right now (e.g., 10 shares × €150 = €1500)', nl: 'Totale waarde van AL je eenheden nu (bijv. 10 aandelen × €150 = €1500)' },
            valueHintShort: { en: 'Total worth of ALL your units right now', nl: 'Totale waarde van al je eenheden nu' },
            totalPurchasePrice: { en: 'Total Purchase Price (€)', nl: 'Totale Aankoopprijs (€)' },
            purchaseHint: { en: 'Total you paid for ALL units (used to calculate gain/loss)', nl: 'Totaal betaald voor ALLE eenheden (voor winst/verlies berekening)' },
            purchaseHintShort: { en: 'Total you paid for ALL units', nl: 'Totaal betaald voor alle eenheden' },
            notesOptional: { en: 'Notes (optional)', nl: 'Notities (optioneel)' },
            saveAsset: { en: 'Save Asset', nl: 'Asset Opslaan' },
            cancel: { en: 'Cancel', nl: 'Annuleren' },

            // Modals - Edit Asset
            editAsset: { en: 'Edit Asset', nl: 'Asset Bewerken' },
            update: { en: 'Update', nl: 'Bijwerken' },

            // Modals - Physical Metal
            metalType: { en: 'Metal Type *', nl: 'Metaal Type *' },
            gold: { en: 'Gold', nl: 'Goud' },
            silver: { en: 'Silver', nl: 'Zilver' },
            platinum: { en: 'Platinum', nl: 'Platina' },
            palladium: { en: 'Palladium', nl: 'Palladium' },
            weight: { en: 'Weight *', nl: 'Gewicht *' },
            weightUnit: { en: 'Weight Unit *', nl: 'Gewichtseenheid *' },
            grams: { en: 'Grams', nl: 'Gram' },
            troyOunces: { en: 'Troy Ounces (oz)', nl: 'Troy Ounces (oz)' },
            kilograms: { en: 'Kilograms', nl: 'Kilogram' },
            purity: { en: 'Purity (%) *', nl: 'Zuiverheid (%) *' },
            purityHint: { en: 'Purity of the metal (e.g., 99.99% for pure gold, 92.5% for sterling silver)', nl: 'Zuiverheid van het metaal (bijv. 99,99% voor puur goud, 92,5% voor sterling zilver)' },
            currentValueAuto: { en: 'Current Value (€) - Auto-calculated', nl: 'Huidige Waarde (€) - Automatisch berekend' },
            calculateValue: { en: 'Calculate Value', nl: 'Bereken Waarde' },

            // Modals - Add Alert
            addPriceAlert: { en: 'Add Price Alert', nl: 'Prijsmelding Toevoegen' },
            asset: { en: 'Asset', nl: 'Asset' },
            targetPrice: { en: 'Target Price (€)', nl: 'Doelprijs (€)' },
            condition: { en: 'Condition', nl: 'Voorwaarde' },
            priceGoesAbove: { en: 'Price goes above target', nl: 'Prijs gaat boven doel' },
            priceGoesBelow: { en: 'Price goes below target', nl: 'Prijs gaat onder doel' },
            createAlert: { en: 'Create Alert', nl: 'Melding Aanmaken' },

            // Modals - Add Transaction
            addTransactionTitle: { en: 'Add Transaction', nl: 'Transactie Toevoegen' },
            dividend: { en: 'Dividend', nl: 'Dividend' },
            fee: { en: 'Fee', nl: 'Kosten' },
            deposit: { en: 'Deposit', nl: 'Storting' },
            withdrawal: { en: 'Withdrawal', nl: 'Opname' },
            assetOptional: { en: 'Asset (optional for cash transactions)', nl: 'Asset (optioneel voor contante transacties)' },
            cashTransaction: { en: '-- Cash Transaction --', nl: '-- Contante Transactie --' },
            date: { en: 'Date *', nl: 'Datum *' },
            quantity: { en: 'Quantity', nl: 'Hoeveelheid' },
            numberOfUnitsPlaceholder: { en: 'Number of units', nl: 'Aantal eenheden' },
            pricePerUnit: { en: 'Price per Unit (€)', nl: 'Prijs per Eenheid (€)' },
            pricePerUnitPlaceholder: { en: 'Price per unit', nl: 'Prijs per eenheid' },
            totalValueRequired: { en: 'Total Value (€) *', nl: 'Totale Waarde (€) *' },
            fees: { en: 'Fees (€)', nl: 'Kosten (€)' },
            notes: { en: 'Notes', nl: 'Notities' },
            optionalNotes: { en: 'Optional notes', nl: 'Optionele notities' },
            save: { en: 'Save', nl: 'Opslaan' },

            // Modals - Add Goal
            createFinancialGoal: { en: 'Create Financial Goal', nl: 'Financieel Doel Aanmaken' },
            goalName: { en: 'Goal Name *', nl: 'Doelnaam *' },
            targetDate: { en: 'Target Date (optional)', nl: 'Streefdatum (optioneel)' },
            createGoal: { en: 'Create Goal', nl: 'Doel Aanmaken' },

            // Modals - Add Dividend
            addDividendPayment: { en: 'Add Dividend Payment', nl: 'Dividendbetaling Toevoegen' },
            amountPerShare: { en: 'Amount Per Share (€)', nl: 'Bedrag Per Aandeel (€)' },
            paymentDate: { en: 'Payment Date', nl: 'Betaaldatum' },
            exDividendDate: { en: 'Ex-Dividend Date (optional)', nl: 'Ex-Dividend Datum (optioneel)' },
            sourceCountry: { en: 'Source Country', nl: 'Bronland' },
            countryHint: { en: 'Country where the dividend originated (for tax purposes)', nl: 'Land waar het dividend vandaan komt (voor belastingdoeleinden)' },
            withholdingTaxRate: { en: 'Withholding Tax Rate (%)', nl: 'Bronbelasting Tarief (%)' },
            withholdingHint: { en: 'Tax rate withheld at source (e.g., 15% for US, 26.375% for Germany)', nl: 'Belastingtarief ingehouden aan de bron (bijv. 15% voor VS, 26,375% voor Duitsland)' },
            saveDividend: { en: 'Save Dividend', nl: 'Dividend Opslaan' },

            // CSV Import
            importT212Csv: { en: 'Import Trading 212 CSV', nl: 'Trading 212 CSV Importeren' },
            csvInstructions: { en: 'Download your transaction history CSV from Trading 212 and paste its contents below. This will backfill your portfolio history from your first trade.', nl: 'Download je transactiegeschiedenis CSV van Trading 212 en plak de inhoud hieronder. Dit vult je portefeuille historie aan vanaf je eerste transactie.' },
            csvContent: { en: 'CSV Content', nl: 'CSV Inhoud' },
            csvPlaceholder: { en: 'Paste your Trading 212 CSV content here...', nl: 'Plak je Trading 212 CSV inhoud hier...' },
            importCsvBtn: { en: 'Import & Backfill', nl: 'Importeren & Aanvullen' },

            // Misc
            priceHistory: { en: 'Price History', nl: 'Prijsgeschiedenis' },
            close: { en: 'Close', nl: 'Sluiten' },
            confirmDelete: { en: 'Are you sure you want to delete', nl: 'Weet je zeker dat je wilt verwijderen' },
            syncing: { en: 'Syncing...', nl: 'Synchroniseren...' },
            syncComplete: { en: 'Sync complete!', nl: 'Synchronisatie voltooid!' },
            updatingPrices: { en: 'Updating prices...', nl: 'Prijzen bijwerken...' },
            pricesUpdated: { en: 'Prices updated!', nl: 'Prijzen bijgewerkt!' },
            error: { en: 'Error', nl: 'Fout' },

            // Box 3 / Tax
            totalWealth: { en: 'Total Wealth', nl: 'Totaal Vermogen' },
            taxFreeAllowance: { en: 'Tax-Free Allowance', nl: 'Heffingsvrij Vermogen' },
            taxableWealth: { en: 'Taxable Wealth', nl: 'Belastbaar Vermogen' },
            deemedReturn: { en: 'Deemed Return', nl: 'Forfaitair Rendement' },
            estimatedTax: { en: 'Estimated Tax', nl: 'Geschatte Belasting' },
            effectiveRate: { en: 'Effective rate', nl: 'Effectief tarief' },
            breakdown: { en: 'Breakdown', nl: 'Specificatie' },
            totalGrossDividends: { en: 'Total Gross Dividends', nl: 'Totaal Bruto Dividenden' },
            taxWithheld: { en: 'Tax withheld', nl: 'Ingehouden belasting' },
            netReceived: { en: 'Net received', nl: 'Netto ontvangen' },
            wealth: { en: 'Wealth', nl: 'Vermogen' },

            // Additional translations
            yearsToRetirement: { en: 'Years to retirement', nl: 'Jaren tot pensioen' },
            yearsToTarget: { en: 'Years to target', nl: 'Jaren tot doel' },
            noPriceHistory: { en: 'No price history available yet.', nl: 'Nog geen prijsgeschiedenis beschikbaar.' },
            currentPricePerUnit: { en: 'Current price per unit', nl: 'Huidige prijs per eenheid' },
            totalValue: { en: 'total value', nl: 'totale waarde' },
            correlation: { en: 'correlation', nl: 'correlatie' },
            noCorrelation: { en: 'Not enough price history data for correlation analysis', nl: 'Niet genoeg prijsgegevens voor correlatie analyse' },
            noSalesRecorded: { en: 'No sales recorded yet. When you sell assets, your profit/loss will be shown here.', nl: 'Nog geen verkopen vastgelegd. Wanneer je assets verkoopt, wordt je winst/verlies hier getoond.' },
            projectedRetirementSavings: { en: 'Projected Retirement Savings', nl: 'Verwacht Pensioenspaargeld' },
        };

        function t(key) {
            const entry = translations[key];
            if (!entry) return key;
            return entry[currentLang] || entry['en'] || key;
        }

        // Apply translations to all data-i18n elements
        function applyTranslations() {
            document.querySelectorAll('[data-i18n]').forEach(el => {
                const key = el.getAttribute('data-i18n');
                el.textContent = t(key);
            });
            document.querySelectorAll('[data-i18n-placeholder]').forEach(el => {
                const key = el.getAttribute('data-i18n-placeholder');
                el.placeholder = t(key);
            });
            document.querySelectorAll('[data-i18n-title]').forEach(el => {
                const key = el.getAttribute('data-i18n-title');
                el.title = t(key);
            });
            document.querySelectorAll('[data-i18n-html]').forEach(el => {
                const key = el.getAttribute('data-i18n-html');
                el.innerHTML = t(key);
            });
        }

        let allAssets = [];
        // Individual asset charts - no global chart variable needed
        function switchView(view) {
            document.querySelectorAll('.view').forEach(v => v.classList.remove('active'));
            document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));

            const viewMap = {
                'dashboard': [0, 'dashboardView', function() { loadData(); loadAnalytics(); }],
                'charts': [1, 'chartsView', function() { loadChartsWithSavedPeriod(); loadAllocation(); }],
                'dividends': [2, 'dividendsView', loadDividends],
                'transactions': [3, 'transactionsView', loadTransactions],
                'planning': [4, 'planningView', loadGoals],
                'alerts': [5, 'alertsView', loadAlerts],
                'settings': [6, 'settingsView', loadConnections]
            };

            if (viewMap[view]) {
                // Save current tab to localStorage and URL first
                localStorage.setItem('activeTab', view);
                history.replaceState(null, '', '#' + view);

                document.querySelectorAll('.tab')[viewMap[view][0]].classList.add('active');
                const viewEl = document.getElementById(viewMap[view][1]);
                if (viewEl) viewEl.classList.add('active');
                try { viewMap[view][2](); } catch(e) { console.warn('Tab load error:', e); }
            }
        }

        function loadData() {
            fetch('/api/portfolio')
                .then(r => r.json())
                .then(data => {
                    allAssets = data.assets;
                    document.getElementById('totalValue').textContent =
                        '€' + Math.round(data.summary.total).toLocaleString();

                    // Rebalancing suggestions
                    const rebalancing = data.rebalancing || [];
                    document.getElementById('rebalancing').innerHTML = rebalancing.length > 0
                        ? rebalancing.map(r => `
                            <div class="alert-item">
                                <div>
                                    <strong>${r.type}</strong>: ${r.action === 'buy' ? 'Buy' : 'Sell'} €${Math.round(r.amount).toLocaleString()}
                                    <br><small style="color: #a8b2c1;">${r.current_percent.toFixed(1)}% → ${r.target_percent}% target</small>
                                </div>
                            </div>
                        `).join('')
                        : '<p style="color: #a8b2c1;">Portfolio is balanced!</p>';

                    renderAssets(allAssets);
                });
        }

        function renderAssets(assets) {
            // Sort by asset type first, then by value (high to low) within each type
            const typeOrder = ['ETF', 'Crypto', 'Commodity', 'Stock'];
            const sortedAssets = [...assets].sort((a, b) => {
                const typeA = typeOrder.indexOf(a.type);
                const typeB = typeOrder.indexOf(b.type);
                if (typeA !== typeB) return typeA - typeB;
                return b.value - a.value;  // Higher value first within same type
            });

            // Group assets by type for display with headers
            let currentType = '';
            let html = '';

            sortedAssets.forEach(a => {
                // Add type header if this is a new type
                if (a.type !== currentType) {
                    currentType = a.type;
                    const typeTotal = sortedAssets.filter(x => x.type === currentType).reduce((sum, x) => sum + x.value, 0);
                    html += `
                        <div style="margin: ${html ? '20px' : '0'} 0 8px 0; padding-bottom: 4px; border-bottom: 1px solid #2a3441;">
                            <strong style="color: #00ff88;">${currentType}s</strong>
                            <span style="color: #a8b2c1; font-size: 12px; margin-left: 8px;">€${Math.round(typeTotal).toLocaleString()}</span>
                        </div>
                    `;
                }

                html += `
                    <div class="asset-card" style="cursor: pointer;" onclick="showAssetChart(${a.id})">
                        <div style="flex: 1;">
                            <strong>${a.name}</strong> (${a.symbol})
                            <br><small style="color: #a8b2c1;">${a.amount.toFixed(a.amount < 1 ? 6 : 2)} ${t('units')}</small>
                        </div>
                        <div style="text-align: right; min-width: 100px;">
                            <div style="font-weight: 600;">€${Math.round(a.value).toLocaleString()}</div>
                            <div id="perf-${a.id}" style="font-size: 12px; color: #a8b2c1;">${t('loading')}</div>
                        </div>
                        <div class="asset-actions" style="margin-left: 12px; display: flex; flex-direction: column; gap: 4px;" onclick="event.stopPropagation();">
                            <button class="btn-small" onclick="editAsset(${a.id})">${t('edit')}</button>
                            <button class="btn-small btn-danger" onclick="deleteAsset(${a.id})">${t('deleteLabel')}</button>
                        </div>
                    </div>
                `;
            });

            document.getElementById('assetList').innerHTML = html;

            // Load performance data for each asset
            assets.forEach(asset => {
                fetch(`/api/performance/${asset.id}`)
                    .then(r => r.json())
                    .then(perf => {
                        if (perf) {
                            const color = perf.total_gain >= 0 ? '#00ff88' : '#ff3366';
                            const perfEl = document.getElementById(`perf-${asset.id}`);
                            if (perfEl) {
                                perfEl.innerHTML = `
                                    <span style="color: ${color};">
                                        ${perf.total_gain >= 0 ? '+' : ''}€${Math.round(perf.total_gain).toLocaleString()}
                                        (${perf.roi_percent >= 0 ? '+' : ''}${perf.roi_percent.toFixed(1)}%)
                                    </span>
                                `;
                            }
                        }
                    });
            });
        }

        function filterAssets() {
            const query = document.getElementById('searchBox').value.toLowerCase();
            const filtered = allAssets.filter(a =>
                a.name.toLowerCase().includes(query) ||
                a.symbol.toLowerCase().includes(query) ||
                a.type.toLowerCase().includes(query)
            );
            renderAssets(filtered);
        }

        // Aggregate history data based on time period
        function aggregateHistory(history, days) {
            if (!history || history.length === 0) return [];

            // Day: show today vs yesterday (raw daily data)
            // Week: show every day (raw daily data)
            if (days <= 7) return history;

            // Month: group by week (use last value of each week)
            if (days <= 30) {
                const weeks = {};
                history.forEach(d => {
                    const date = new Date(d.date);
                    // Get ISO week start (Monday)
                    const dayOfWeek = date.getDay() || 7; // Make Sunday = 7
                    const weekStart = new Date(date);
                    weekStart.setDate(date.getDate() - dayOfWeek + 1);
                    const weekKey = weekStart.toISOString().split('T')[0];
                    // Keep the last (most recent) entry per week
                    weeks[weekKey] = {...d, date: 'Week of ' + weekKey};
                });
                return Object.values(weeks);
            }

            // Year / All Time: group by month (use last value of each month)
            const months = {};
            const monthNames = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
                               'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
            history.forEach(d => {
                const date = new Date(d.date);
                const monthKey = date.getFullYear() + '-' + String(date.getMonth() + 1).padStart(2, '0');
                const label = monthNames[date.getMonth()] + ' ' + date.getFullYear();
                // Keep the last (most recent) entry per month
                months[monthKey] = {...d, date: label};
            });
            return Object.values(months);
        }

        function loadCharts(days = 30) {
            // For the Day view (days=1), fetch more data to ensure we have at least 2 points
            const fetchDays = days === 1 ? 7 : days;
            // Get portfolio history grouped by asset type
            fetch(`/api/history?days=${fetchDays}`)
                .then(r => r.json())
                .then(rawHistory => {
                    const container = document.getElementById('individualChartsContainer');
                    container.innerHTML = ''; // Clear existing charts

                    // For Day view, take only the last 2 data points (today vs previous day)
                    if (days === 1 && rawHistory && rawHistory.length > 2) {
                        rawHistory = rawHistory.slice(-2);
                    }

                    // Check if we have data
                    if (!rawHistory || rawHistory.length === 0) {
                        container.innerHTML = `
                            <p style="color: #a8b2c1; text-align: center; padding: 40px; grid-column: 1/-1;">
                                ${t('noPortfolioHistory')}<br>
                                <small>${t('historyCollected')}</small>
                            </p>
                        `;
                        return;
                    }

                    // Aggregate data based on period
                    const history = aggregateHistory(rawHistory, days);

                    // Define asset types to display (Total Portfolio first, then individual types)
                    const assetTypes = [
                        { key: 'total', label: t('totalPortfolio'), color: '#00ff88' },
                        { key: 'etf', label: t('etfs'), color: '#0066ff' },
                        { key: 'crypto', label: t('crypto'), color: '#ff9500' },
                        { key: 'stock', label: t('stocks'), color: '#ff3366' },
                        { key: 'commodity', label: t('commodities'), color: '#9500ff' }
                    ];

                    // Create a chart for each asset type that has data
                    assetTypes.forEach(type => {
                        // Check if this type has any value
                        const hasData = history.some(d => d[type.key] > 0);
                        if (!hasData) return; // Skip types with no data

                        // Create chart container
                        const chartDiv = document.createElement('div');
                        chartDiv.style.cssText = 'background: #1e2530; padding: 16px; border-radius: 8px;';
                        chartDiv.innerHTML = `
                            <h4 style="margin: 0 0 12px 0; color: #fff;">${type.label}</h4>
                            <canvas id="chart-${type.key}" height="150"></canvas>
                        `;
                        container.appendChild(chartDiv);

                        // Create chart
                        const ctx = document.getElementById(`chart-${type.key}`).getContext('2d');

                        new Chart(ctx, {
                            type: 'line',
                            data: {
                                labels: history.map(d => d.date),
                                datasets: [{
                                    label: type.label,
                                    data: history.map(d => d[type.key]),
                                    borderColor: type.color,
                                    backgroundColor: type.color + '1a',
                                    tension: 0,
                                    fill: false,
                                    pointRadius: 0,
                                    pointHoverRadius: 6,
                                    pointHoverBackgroundColor: type.color,
                                    pointHoverBorderColor: '#fff',
                                    pointHoverBorderWidth: 2
                                }]
                            },
                            options: {
                                responsive: true,
                                maintainAspectRatio: true,
                                plugins: {
                                    legend: {
                                        display: false
                                    },
                                    tooltip: {
                                        callbacks: {
                                            label: function(context) {
                                                return '€' + context.parsed.y.toLocaleString('en-US', {
                                                    minimumFractionDigits: 2,
                                                    maximumFractionDigits: 2
                                                });
                                            }
                                        }
                                    }
                                },
                                scales: {
                                    y: {
                                        ticks: {
                                            color: '#a8b2c1',
                                            callback: function(value) {
                                                return '€' + value.toLocaleString('en-US', {
                                                    minimumFractionDigits: 2,
                                                    maximumFractionDigits: 2
                                                });
                                            }
                                        },
                                        grid: { color: '#2a3441' },
                                        beginAtZero: (days >= 9999)
                                    },
                                    x: {
                                        ticks: {
                                            color: '#a8b2c1',
                                            maxTicksLimit: 6
                                        },
                                        grid: { color: '#2a3441' }
                                    }
                                }
                            }
                        });
                    });

                    // Adjust grid columns based on number of charts
                    const chartCount = container.children.length;
                    if (chartCount === 1) {
                        container.style.gridTemplateColumns = '1fr';
                    } else if (chartCount === 2 || chartCount === 4) {
                        container.style.gridTemplateColumns = 'repeat(2, 1fr)';
                    } else {
                        container.style.gridTemplateColumns = 'repeat(3, 1fr)';
                    }
                })
                .catch(err => {
                    console.error('Failed to load charts:', err);
                    const container = document.getElementById('individualChartsContainer');
                    container.innerHTML = `
                        <p style="color: #ff3366; text-align: center; padding: 40px; grid-column: 1/-1;">
                            Error loading chart data
                        </p>
                    `;
                });
        }

        function loadChartsWithPeriod(days, buttonElement) {
            // Remove 'active' class from all period buttons
            document.querySelectorAll('[data-period]').forEach(btn => btn.classList.remove('active'));
            // Add 'active' class to clicked button
            buttonElement.classList.add('active');
            // Save selected period to localStorage
            localStorage.setItem('chartPeriod', days);
            // Reload charts with new period
            loadCharts(days);
        }

        function loadChartsWithSavedPeriod() {
            // Get saved period from localStorage, default to 30 days (1 month)
            const savedPeriod = localStorage.getItem('chartPeriod') || '30';

            // Set the correct button as active
            document.querySelectorAll('[data-period]').forEach(btn => {
                btn.classList.remove('active');
                if (btn.getAttribute('data-period') === savedPeriod) {
                    btn.classList.add('active');
                }
            });

            // Load charts with saved period
            loadCharts(parseInt(savedPeriod));
        }

        function loadAlerts() {
            fetch('/api/alerts')
                .then(r => r.json())
                .then(data => {
                    document.getElementById('alertsList').innerHTML = data.length > 0
                        ? data.map(a => `
                            <div class="alert-item">
                                <div>
                                    <strong>${a.name}</strong> (${a.symbol})
                                    <br><small style="color: #a8b2c1;">
                                        ${a.condition === 'above' ? t('alertWhenAbove') : t('alertWhenBelow')} €${a.target_price.toLocaleString()}
                                        ${a.is_active ? '<span style="color: #00ff88;">• Active</span>' : '<span style="color: #ff3366;">• ' + t('triggered') + '</span>'}
                                    </small>
                                </div>
                                <button class="btn-small btn-danger" onclick="deleteAlert(${a.id})">${t('deleteAlert')}</button>
                            </div>
                        `).join('')
                        : '<p style="color: #a8b2c1;">' + t('noAlerts') + '</p>';
                });
        }
        
        function loadConnections() {
            fetch('/api/connections')
                .then(r => r.json())
                .then(data => {
                    if (data.trading212?.connected) {
                        document.getElementById('t212Status').textContent = 'Connected';
                        document.getElementById('t212Status').className = 'status-badge connected';
                        document.getElementById('disconnectT212').style.display = 'inline-block';
                        document.getElementById('backfillT212').style.display = 'inline-block';
                        document.getElementById('csvImportT212').style.display = 'inline-block';
                    }
                    if (data.bitvavo?.connected) {
                        document.getElementById('bitvavoStatus').textContent = 'Connected';
                        document.getElementById('bitvavoStatus').className = 'status-badge connected';
                        document.getElementById('disconnectBitvavo').style.display = 'inline-block';
                    }
                });
        }
        
        function updateAllPrices() {
            showSuccess('Updating all prices...');
            fetch('/api/update-all', {method: 'POST'})
                .then(r => r.json())
                .then(data => {
                    const total = (data.crypto || 0) + (data.stocks || 0) + (data.commodities || 0);
                    showSuccess(`Updated ${total} assets!`);
                    loadData();
                });
        }

        function openAddAsset() {
            document.getElementById('addAssetModal').classList.add('show');
        }

        function openAddAlert() {
            // Populate asset dropdown
            const select = document.getElementById('alertAsset');
            select.innerHTML = allAssets.map(a =>
                `<option value="${a.id}" data-symbol="${a.symbol}">${a.name} (${a.symbol})</option>`
            ).join('');
            document.getElementById('addAlertModal').classList.add('show');
        }

        function closeModal(modalId) {
            document.getElementById(modalId).classList.remove('show');
        }

        function togglePhysicalMetalFields() {
            const type = document.getElementById('assetType').value;
            const standardFields = document.getElementById('standardFields');
            const metalFields = document.getElementById('physicalMetalFields');

            if (type === 'Physical Metal') {
                standardFields.style.display = 'none';
                metalFields.style.display = 'block';
                // Auto-fill symbol with metal type
                const metalType = document.getElementById('metalType').value;
                document.getElementById('assetSymbol').value = metalType;
                document.getElementById('assetName').value = 'Physical ' + metalType.charAt(0) + metalType.slice(1).toLowerCase();
            } else {
                standardFields.style.display = 'block';
                metalFields.style.display = 'none';
            }
        }

        async function calculateMetalValue() {
            const metalType = document.getElementById('metalType').value;
            const weight = parseFloat(document.getElementById('metalWeight').value);
            const unit = document.getElementById('metalWeightUnit').value;
            const purity = parseFloat(document.getElementById('metalPurity').value);

            if (!weight || !purity) {
                alert('[ERROR] Please enter weight and purity');
                return;
            }

            try {
                // Fetch current metal prices from metals API
                const response = await fetch('https://api.metals.live/v1/spot');
                const data = await response.json();

                // Get price per gram in EUR
                let pricePerGram = 0;
                if (metalType === 'GOLD') {
                    pricePerGram = data[0].price / 31.1035; // Convert oz to grams
                } else if (metalType === 'SILVER') {
                    pricePerGram = data[1].price / 31.1035;
                } else if (metalType === 'PLATINUM') {
                    pricePerGram = data[2].price / 31.1035;
                } else if (metalType === 'PALLADIUM') {
                    pricePerGram = data[3].price / 31.1035;
                }

                // Convert weight to grams
                let weightInGrams = weight;
                if (unit === 'oz') {
                    weightInGrams = weight * 31.1035;
                } else if (unit === 'kg') {
                    weightInGrams = weight * 1000;
                }

                // Calculate value considering purity
                const pureWeight = weightInGrams * (purity / 100);
                const value = pureWeight * pricePerGram;

                document.getElementById('metalValue').value = value.toFixed(2);

                // Also set the amount field (weight in grams for tracking)
                document.getElementById('assetAmount').value = weightInGrams.toFixed(2);
                document.getElementById('assetValue').value = value.toFixed(2);

                alert(`[SUCCESS] Calculated value: EUR ${value.toFixed(2)}`);
            } catch (error) {
                alert('[ERROR] Could not fetch metal prices. Please enter value manually.');
                console.error(error);
            }
        }

        function saveAsset() {
            const name = document.getElementById('assetName').value.trim();
            const symbol = document.getElementById('assetSymbol').value.trim();
            const type = document.getElementById('assetType').value;
            const amount = parseFloat(document.getElementById('assetAmount').value);
            const value = parseFloat(document.getElementById('assetValue').value);
            const purchaseInput = document.getElementById('assetPurchase').value;
            const purchase_price = purchaseInput ? parseFloat(purchaseInput) : 0;
            const notes = document.getElementById('assetNotes').value.trim();

            // Validation
            if (!name) {
                alert('Please enter asset name');
                return;
            }
            if (!symbol) {
                alert('Please enter asset symbol');
                return;
            }
            if (isNaN(amount) || amount <= 0) {
                alert('Please enter a valid number of units (must be greater than 0)');
                return;
            }
            if (isNaN(value) || value <= 0) {
                alert('Please enter a valid current value (must be greater than 0)');
                return;
            }

            const asset = {
                name: name,
                symbol: symbol,
                type: type,
                amount: amount,
                value: value,
                purchase_price: purchase_price,
                notes: notes
            };

            console.log('Saving asset:', asset);

            fetch('/api/assets', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(asset)
            })
            .then(r => {
                if (!r.ok) throw new Error('Failed to save asset');
                return r.json();
            })
            .then(() => {
                closeModal('addAssetModal');
                showSuccess('Asset added successfully!');
                loadData();
                // Clear form
                document.getElementById('assetName').value = '';
                document.getElementById('assetSymbol').value = '';
                document.getElementById('assetAmount').value = '';
                document.getElementById('assetValue').value = '';
                document.getElementById('assetPurchase').value = '0';
                document.getElementById('assetNotes').value = '';
            })
            .catch(err => {
                console.error('Error saving asset:', err);
                alert('Failed to save asset. Check console for details.');
            });
        }

        function formatEuro(num) {
            return parseFloat(num).toLocaleString('nl-NL', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
        }

        function parseEuro(str) {
            // Convert "10.875,21" back to 10875.21
            return parseFloat(str.replace(/\./g, '').replace(',', '.'));
        }

        function editAsset(id) {
            const asset = allAssets.find(a => a.id === id);
            if (!asset) return;

            document.getElementById('editAssetId').value = asset.id;
            document.getElementById('editAssetName').value = asset.name;
            document.getElementById('editAssetSymbol').value = asset.symbol;
            document.getElementById('editAssetType').value = asset.type;
            document.getElementById('editAssetAmount').value = asset.amount;
            document.getElementById('editAssetValue').value = formatEuro(asset.value);
            document.getElementById('editAssetPurchase').value = formatEuro(asset.purchase_price);
            document.getElementById('editAssetNotes').value = asset.notes || '';

            document.getElementById('editAssetModal').classList.add('show');
        }

        function updateAsset() {
            const id = document.getElementById('editAssetId').value;
            const asset = {
                name: document.getElementById('editAssetName').value,
                symbol: document.getElementById('editAssetSymbol').value,
                type: document.getElementById('editAssetType').value,
                amount: parseFloat(document.getElementById('editAssetAmount').value),
                value: parseEuro(document.getElementById('editAssetValue').value),
                purchase_price: parseEuro(document.getElementById('editAssetPurchase').value),
                notes: document.getElementById('editAssetNotes').value
            };

            fetch(`/api/assets/${id}`, {
                method: 'PUT',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(asset)
            })
            .then(r => r.json())
            .then(() => {
                closeModal('editAssetModal');
                showSuccess('Asset updated successfully!');
                loadData();
            });
        }

        function deleteAsset(id) {
            if (!confirm('Are you sure you want to delete this asset?')) return;

            fetch(`/api/assets/${id}`, {method: 'DELETE'})
                .then(r => r.json())
                .then(() => {
                    showSuccess('Asset deleted successfully!');
                    loadData();
                });
        }

        function saveAlert() {
            const selectEl = document.getElementById('alertAsset');
            const selectedOption = selectEl.options[selectEl.selectedIndex];
            const alert = {
                asset_id: parseInt(selectEl.value),
                symbol: selectedOption.getAttribute('data-symbol'),
                target_price: parseFloat(document.getElementById('alertPrice').value),
                condition: document.getElementById('alertCondition').value
            };

            if (!alert.target_price || alert.target_price <= 0) {
                alert('Please enter a valid target price');
                return;
            }

            fetch('/api/alerts', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(alert)
            })
            .then(r => r.json())
            .then(() => {
                closeModal('addAlertModal');
                showSuccess('Price alert created!');
                loadAlerts();
            });
        }

        function deleteAlert(id) {
            if (!confirm('Delete this alert?')) return;

            fetch(`/api/alerts/${id}`, {method: 'DELETE'})
                .then(r => r.json())
                .then(() => {
                    showSuccess('Alert deleted!');
                    loadAlerts();
                });
        }
        
        function connectT212() {
            const key = document.getElementById('t212Key').value;
            const secret = document.getElementById('t212Secret').value;
            if (!key || !secret) { alert('Enter both API Key ID and API Secret'); return; }

            fetch('/api/connect', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({platform: 'trading212', api_key: key, api_secret: secret})
            })
            .then(r => r.json())
            .then(data => {
                if (data.success) {
                    alert('[SUCCESS] Connected!');
                    loadConnections();
                } else {
                    alert('[ERROR] ' + data.error);
                }
            });
        }
        
        function disconnectT212() {
            fetch('/api/disconnect', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({platform: 'trading212'})
            }).then(() => { alert('Disconnected'); loadConnections(); });
        }

        function backfillHistory() {
            if (!confirm('This will fetch your Trading 212 transaction history and reconstruct your portfolio values going back to your first purchase. This may take several minutes. Continue?')) {
                return;
            }

            const button = document.getElementById('backfillT212');
            button.disabled = true;
            button.textContent = '[WAIT] Backfilling...';

            fetch('/api/backfill-history', {method: 'POST'})
                .then(r => r.json())
                .then(data => {
                    button.disabled = false;
                    button.textContent = 'Backfill History';
                    if (data.success) {
                        alert(`[SUCCESS] Successfully backfilled ${data.backfilled} days of portfolio history!`);
                        loadCharts();  // Reload charts to show new data
                    } else {
                        alert('[ERROR] Error: ' + data.error);
                    }
                })
                .catch(err => {
                    button.disabled = false;
                    button.textContent = 'Backfill History';
                    alert('[ERROR] Error: ' + err);
                });
        }

        function connectBitvavo() {
            const key = document.getElementById('bitvavoKey').value;
            const secret = document.getElementById('bitvavoSecret').value;
            if (!key || !secret) { alert('Enter both key and secret'); return; }

            fetch('/api/connect', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({platform: 'bitvavo', api_key: key, api_secret: secret})
            })
            .then(r => r.json())
            .then(data => {
                if (data.success) {
                    alert('[SUCCESS] Connected!');
                    loadConnections();
                } else {
                    alert('[ERROR] ' + data.error);
                }
            });
        }
        
        function disconnectBitvavo() {
            fetch('/api/disconnect', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({platform: 'bitvavo'})
            }).then(() => { alert('Disconnected'); loadConnections(); });
        }
        
        function syncAll() {
            fetch('/api/sync-all', {method: 'POST'})
                .then(r => r.json())
                .then(data => {
                    let msg = 'Synced: ';
                    if (data.trading212?.success) msg += `T212: ${data.trading212.synced} `;
                    if (data.bitvavo?.success) msg += `Bitvavo: ${data.bitvavo.synced}`;
                    alert(msg);
                    loadData();
                });
        }
        
        function showSuccess(msg) {
            const banner = document.getElementById('successBanner');
            banner.textContent = msg;
            banner.classList.add('show');
            setTimeout(() => banner.classList.remove('show'), 3000);
        }

        // Transactions
        function openAddTransaction() {
            const select = document.getElementById('transactionAsset');
            select.innerHTML = '<option value="">-- Cash Transaction --</option>' +
                allAssets.map(a => `<option value="${a.id}">${a.name} (${a.symbol})</option>`).join('');
            document.getElementById('transactionDate').value = new Date().toISOString().split('T')[0];
            document.getElementById('addTransactionModal').classList.add('show');
        }

        function saveTransaction() {
            const data = {
                asset_id: document.getElementById('transactionAsset').value || null,
                type: document.getElementById('transactionType').value,
                symbol: allAssets.find(a => a.id == document.getElementById('transactionAsset').value)?.symbol,
                quantity: parseFloat(document.getElementById('transactionQuantity').value) || null,
                price_per_unit: parseFloat(document.getElementById('transactionPrice').value) || null,
                total_value: parseFloat(document.getElementById('transactionTotal').value),
                fees: parseFloat(document.getElementById('transactionFees').value) || 0,
                notes: document.getElementById('transactionNotes').value,
                transaction_date: document.getElementById('transactionDate').value
            };

            fetch('/api/transactions', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(data)
            })
            .then(r => r.json())
            .then(() => {
                closeModal('addTransactionModal');
                showSuccess('Transaction added!');
                loadTransactions();
            });
        }

        function loadTransactions() {
            // Load realized gains
            loadRealizedGains();

            // Load transaction history
            fetch('/api/transactions')
                .then(r => r.json())
                .then(transactions => {
                    document.getElementById('transactionsList').innerHTML = transactions.length > 0
                        ? transactions.map(tx => `
                            <div class="asset-card">
                                <div>
                                    <strong>${tx.type.toUpperCase()}</strong> ${tx.asset_name || t('cash')}
                                    <br><small style="color: #a8b2c1;">
                                        ${tx.transaction_date} • ${tx.quantity ? tx.quantity + ' ' + t('units') + ' @ €' + tx.price_per_unit : ''}
                                    </small>
                                </div>
                                <div style="text-align: right;">
                                    <div style="font-weight: 600; color: ${tx.type === 'buy' || tx.type === 'deposit' ? '#00ff88' : '#ff3366'};">
                                        €${Math.abs(tx.total_value).toLocaleString()}
                                    </div>
                                </div>
                            </div>
                        `).join('')
                        : '<p style="color: #a8b2c1;">' + t('noTransactions') + '</p>';
                });
        }

        function loadRealizedGains() {
            fetch('/api/realized-gains')
                .then(r => r.json())
                .then(data => {
                    const summary = data.summary;
                    const gains = data.transactions;

                    // Update summary metrics
                    const gainColor = summary.total_gain >= 0 ? '#00ff88' : '#ff3366';
                    document.getElementById('totalRealizedGain').innerHTML =
                        `<span style="color: ${gainColor}">${summary.total_gain >= 0 ? '+' : ''}€${Math.round(summary.total_gain).toLocaleString()}</span>`;
                    document.getElementById('totalSoldValue').textContent =
                        '€' + Math.round(summary.total_sold).toLocaleString();
                    document.getElementById('totalSalesCount').textContent =
                        summary.num_sales.toString();

                    // Display individual sales
                    document.getElementById('realizedGainsList').innerHTML = gains.length > 0
                        ? gains.map(g => {
                            const color = g.gain_loss >= 0 ? '#00ff88' : '#ff3366';
                            const sign = g.gain_loss >= 0 ? '+' : '';
                            return `
                                <div class="asset-card">
                                    <div>
                                        <strong>${g.asset_name}</strong> (${g.symbol})
                                        <br><small style="color: #a8b2c1;">
                                            ${g.date} • ${t('soldAt')} ${g.quantity} @ €${g.sell_price?.toFixed(2) || '0.00'}
                                            <br>${t('avgBuyPrice')}: €${g.avg_buy_price?.toFixed(2) || '0.00'} • ${t('fees')}: €${g.fees?.toFixed(2) || '0.00'}
                                        </small>
                                    </div>
                                    <div style="text-align: right;">
                                        <div style="font-weight: 600; color: ${color};">
                                            ${sign}€${Math.round(g.gain_loss).toLocaleString()}
                                        </div>
                                        <small style="color: ${color};">${sign}${g.gain_percent.toFixed(1)}%</small>
                                    </div>
                                </div>
                            `;
                        }).join('')
                        : '<p style="color: #a8b2c1;">' + t('noSalesRecorded') + '</p>';
                });
        }

        function showAssetChart(assetId) {
            const asset = allAssets.find(a => a.id === assetId);
            const pricePerUnit = asset.amount > 0 ? (asset.value / asset.amount) : 0;
            const chartId = 'assetChart_' + assetId + '_' + Date.now();
            const containerId = 'assetChartContainer_' + assetId + '_' + Date.now();
            const modal = document.createElement('div');
            modal.className = 'modal show';
            modal.innerHTML = `
                <div class="modal-content">
                    <h2>${asset.name} (${asset.symbol}) - ${t('priceHistory')}</h2>
                    <div id="${containerId}">
                        <p style="color: #a8b2c1;">${t('loading')}</p>
                        <canvas id="${chartId}"></canvas>
                    </div>
                    <button class="btn" onclick="this.parentElement.parentElement.remove()" style="margin-top: 20px;">${t('close')}</button>
                </div>
            `;
            document.body.appendChild(modal);

            const container = document.getElementById(containerId);

            fetch(`/api/asset-history/${assetId}`)
                .then(r => r.json())
                .then(data => {
                    if (!document.getElementById(containerId)) return;
                    if (!data || data.length === 0) {
                        container.innerHTML = `
                            <div style="text-align: center; padding: 20px;">
                                <p style="color: #a8b2c1; margin-bottom: 16px;">${t('noPriceHistory')}</p>
                                <div style="background: #1e2530; padding: 16px; border-radius: 8px; display: inline-block;">
                                    <div style="font-size: 24px; font-weight: bold; color: #00ff88;">
                                        €${pricePerUnit.toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2})}
                                    </div>
                                    <div style="color: #a8b2c1; font-size: 14px;">${t('currentPricePerUnit')}</div>
                                    <div style="margin-top: 12px; color: #fff;">
                                        <strong>€${asset.value.toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2})}</strong>
                                        <span style="color: #a8b2c1;"> ${t('totalValue')}</span>
                                    </div>
                                    <div style="color: #a8b2c1; font-size: 12px; margin-top: 4px;">
                                        ${asset.amount.toFixed(asset.amount < 1 ? 6 : 2)} ${t('units')}
                                    </div>
                                </div>
                            </div>
                        `;
                        return;
                    }

                    container.querySelector('p')?.remove();
                    const ctx = document.getElementById(chartId).getContext('2d');
                    new Chart(ctx, {
                        type: 'line',
                        data: {
                            labels: data.map(d => d.date),
                            datasets: [{
                                label: 'Price (€)',
                                data: data.map(d => d.price),
                                borderColor: '#00ff88',
                                backgroundColor: 'rgba(0, 255, 136, 0.1)',
                                tension: 0,
                                pointRadius: 0,
                                pointHoverRadius: 6,
                                pointHoverBackgroundColor: '#00ff88',
                                pointHoverBorderColor: '#fff',
                                pointHoverBorderWidth: 2
                            }]
                        },
                        options: {
                            responsive: true,
                            plugins: {
                                legend: { labels: { color: '#fff' } },
                                tooltip: {
                                    callbacks: {
                                        label: function(context) {
                                            return 'Price: €' + context.parsed.y.toLocaleString('en-US', {
                                                minimumFractionDigits: 2,
                                                maximumFractionDigits: 2
                                            });
                                        }
                                    }
                                }
                            },
                            scales: {
                                y: {
                                    ticks: {
                                        color: '#a8b2c1',
                                        callback: function(value) {
                                            return '€' + value.toLocaleString('en-US', {
                                                minimumFractionDigits: 2,
                                                maximumFractionDigits: 2
                                            });
                                        }
                                    },
                                    grid: { color: '#2a3441' }
                                },
                                x: { ticks: { color: '#a8b2c1' }, grid: { color: '#2a3441' } }
                            }
                        }
                    });
                })
                .catch(err => {
                    console.warn('Error loading asset chart:', err);
                    if (document.getElementById(containerId)) {
                        container.innerHTML = '<p style="color: #ff3366; padding: 20px;">' + t('error') + ': ' + err.message + '</p>';
                    }
                });
        }

        // CSV Import
        function openCSVImport() {
            document.getElementById('csvImportModal').classList.add('show');
        }

        function importCSV() {
            const csvContent = document.getElementById('csvContent').value;

            if (!csvContent.trim()) {
                alert('Please paste your Trading 212 CSV content');
                return;
            }

            if (!confirm('This will import your transaction history and backfill portfolio data. This may take several minutes. Continue?')) {
                return;
            }

            closeModal('csvImportModal');
            showSuccess('Importing CSV and backfilling history... This may take a few minutes.');

            fetch('/api/import-csv', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({csv_content: csvContent})
            })
            .then(r => r.json())
            .then(data => {
                if (data.success) {
                    alert(`[SUCCESS] Successfully imported CSV and backfilled ${data.backfilled} days of portfolio history!`);
                    loadCharts();  // Reload charts to show new data
                    document.getElementById('csvContent').value = '';  // Clear textarea
                } else {
                    alert('[ERROR] Error: ' + data.error);
                }
            })
            .catch(err => {
                alert('[ERROR] Error: ' + err);
            });
        }

        // Goals
        function openAddGoal() {
            document.getElementById('addGoalModal').classList.add('show');
        }

        function editGoal(id, name, targetAmount, targetDate) {
            document.getElementById('editGoalId').value = id;
            document.getElementById('editGoalName').value = name;
            document.getElementById('editGoalAmount').value = targetAmount;
            document.getElementById('editGoalDate').value = targetDate || '';
            applyTranslations();
            document.getElementById('editGoalModal').classList.add('show');
        }

        function updateGoal() {
            const id = document.getElementById('editGoalId').value;
            const data = {
                name: document.getElementById('editGoalName').value,
                target_amount: parseFloat(document.getElementById('editGoalAmount').value),
                target_date: document.getElementById('editGoalDate').value || null
            };

            fetch('/api/goals/' + id, {
                method: 'PUT',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(data)
            })
            .then(r => r.json())
            .then(() => {
                closeModal('editGoalModal');
                showSuccess(t('goalUpdated'));
                loadGoals();
            });
        }

        function saveGoal() {
            const data = {
                name: document.getElementById('goalName').value,
                target_amount: parseFloat(document.getElementById('goalAmount').value),
                target_date: document.getElementById('goalDate').value || null
            };

            fetch('/api/goals', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(data)
            })
            .then(r => r.json())
            .then(() => {
                closeModal('addGoalModal');
                showSuccess('Goal created!');
                loadGoals();
            });
        }

        function loadGoals() {
            fetch('/api/goals')
                .then(r => r.json())
                .then(goals => {
                    document.getElementById('goalsList').innerHTML = goals.length > 0
                        ? goals.map(g => `
                            <div class="card" style="background: #1e2530; margin-bottom: 12px;">
                                <div style="display: flex; justify-content: space-between; align-items: center;">
                                    <div>
                                        <strong>${g.name}</strong>
                                        <br><small style="color: #a8b2c1;">
                                            €${Math.round(g.current_amount).toLocaleString()} / €${Math.round(g.target_amount).toLocaleString()}
                                            ${g.target_date ? ' • ' + t('goalTarget') + ': ' + g.target_date : ''}
                                        </small>
                                    </div>
                                    <div style="display: flex; flex-direction: column; gap: 4px;">
                                        <button class="btn-small" onclick="editGoal(${g.id}, '${g.name.replace(/'/g, "\\'")}', ${g.target_amount}, '${g.target_date || ''}')">${t('editGoal')}</button>
                                        <button class="btn-small btn-danger" onclick="deleteGoal(${g.id})">${t('deleteGoal')}</button>
                                    </div>
                                </div>
                                <div style="background: #2a3441; border-radius: 8px; height: 8px; margin-top: 12px; overflow: hidden;">
                                    <div style="background: #00ff88; height: 100%; width: ${Math.min(g.progress_percent, 100)}%;"></div>
                                </div>
                                <small style="color: #00ff88; margin-top: 4px; display: block;">
                                    ${g.progress_percent.toFixed(1)}% ${t('percentComplete')}
                                </small>
                            </div>
                        `).join('')
                        : '<p style="color: #a8b2c1;">' + t('noGoals') + '</p>';
                });
        }

        function deleteGoal(id) {
            if (!confirm(t('deleteThisGoal'))) return;

            fetch(`/api/goals/${id}`, {method: 'DELETE'})
                .then(() => {
                    showSuccess(t('goalDeleted'));
                    loadGoals();
                });
        }

        // Retirement Calculator
        function setRetirementMode(mode) {
            const forwardBtn = document.getElementById('retireModeForward');
            const reverseBtn = document.getElementById('retireModeReverse');
            const forwardForm = document.getElementById('retirementForward');
            const reverseForm = document.getElementById('retirementReverse');
            const resultDiv = document.getElementById('retirementResult');

            if (mode === 'forward') {
                forwardBtn.classList.add('active');
                reverseBtn.classList.remove('active');
                forwardForm.style.display = 'block';
                reverseForm.style.display = 'none';
            } else {
                forwardBtn.classList.remove('active');
                reverseBtn.classList.add('active');
                forwardForm.style.display = 'none';
                reverseForm.style.display = 'block';
            }
            resultDiv.innerHTML = '';
        }

        function calculateRetirement() {
            const data = {
                current_age: parseInt(document.getElementById('retireCurrentAge').value),
                retirement_age: parseInt(document.getElementById('retireRetirementAge').value),
                current_savings: parseFloat(document.getElementById('retireCurrentSavings').value),
                monthly_contribution: parseFloat(document.getElementById('retireMonthly').value),
                expected_return: parseFloat(document.getElementById('retireReturn').value) / 100
            };

            fetch('/api/retirement/calculate', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(data)
            })
            .then(r => r.json())
            .then(result => {
                document.getElementById('retirementResult').innerHTML = `
                    <div class="card" style="background: #1e2530;">
                        <h3 style="color: #00ff88;">${t('projectedRetirementSavings')}</h3>
                        <div style="font-size: 36px; font-weight: 700; margin: 16px 0;">
                            €${Math.round(result.projected_savings).toLocaleString()}
                        </div>
                        <div style="color: #a8b2c1;">
                            <p>${t('yearsToRetirement')}: ${result.years_to_retirement}</p>
                            <p>${t('totalContributions')}: €${Math.round(result.total_contributions).toLocaleString()}</p>
                            <p>${t('growthFromCurrent')}: €${Math.round(result.growth_from_current).toLocaleString()}</p>
                            <p>${t('growthFromContrib')}: €${Math.round(result.growth_from_contributions).toLocaleString()}</p>
                        </div>
                    </div>
                `;
            });
        }

        function calculateRequiredContribution() {
            const data = {
                current_age: parseInt(document.getElementById('reverseCurrentAge').value),
                target_age: parseInt(document.getElementById('reverseTargetAge').value),
                current_savings: parseFloat(document.getElementById('reverseCurrentSavings').value) || 0,
                target_amount: parseFloat(document.getElementById('reverseTargetAmount').value),
                expected_return: parseFloat(document.getElementById('reverseReturn').value) / 100
            };

            fetch('/api/retirement/required-contribution', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(data)
            })
            .then(r => r.json())
            .then(result => {
                document.getElementById('retirementResult').innerHTML = `
                    <div class="card" style="background: #1e2530;">
                        <h3 style="color: #00ff88;">${t('requiredMonthly')}</h3>
                        <div style="font-size: 36px; font-weight: 700; margin: 16px 0;">
                            €${Math.round(result.required_monthly).toLocaleString()}${t('perMonth')}
                        </div>
                        <div style="color: #a8b2c1;">
                            <p>${t('yearsToTarget')}: ${result.years_to_target}</p>
                            <p>${t('targetAmountLabel')}: €${Math.round(result.target_amount).toLocaleString()}</p>
                            <p>${t('currentWillGrowTo')}: €${Math.round(result.future_value_current).toLocaleString()}</p>
                            <p>${t('amountFromContrib')}: €${Math.round(result.amount_from_contributions).toLocaleString()}</p>
                            <p>${t('totalYouWillContrib')}: €${Math.round(result.total_contributions).toLocaleString()}</p>
                            <p>${t('growthFromContrib')}: €${Math.round(result.growth_from_contributions).toLocaleString()}</p>
                        </div>
                    </div>
                `;
            });
        }

        // Correlation
        function loadCorrelation() {
            fetch('/api/correlation')
                .then(r => r.json())
                .then(correlations => {
                    document.getElementById('correlationList').innerHTML = correlations.length > 0
                        ? correlations.map(c => {
                            const color = c.correlation > 0 ? '#00ff88' : '#ff3366';
                            return `
                                <div class="asset-card">
                                    <div>
                                        <strong>${c.asset1}</strong> ↔ <strong>${c.asset2}</strong>
                                        <br><small style="color: #a8b2c1;">${c.strength} ${c.direction} correlation</small>
                                    </div>
                                    <div style="text-align: right; color: ${color};">
                                        ${(c.correlation * 100).toFixed(1)}%
                                    </div>
                                </div>
                            `;
                        }).join('')
                        : '<p style="color: #a8b2c1;">Not enough price history data for correlation analysis</p>';
                });
        }

        // Phase 1: Analytics Functions
        function loadAnalytics() {
            // Load return metrics from portfolio summary
            fetch('/api/portfolio')
                .then(r => r.json())
                .then(data => {
                    const summary = data.summary;
                    const totalGain = summary.total_gain || 0;
                    const totalCost = summary.total_cost || 0;
                    const roiPercent = summary.total_gain_percent || 0;

                    // Calculate annualized return using CAGR formula
                    // Annualized = (1 + ROI)^(1/years) - 1
                    let annualizedReturn = roiPercent;
                    if (summary.portfolio_start_date) {
                        const startDate = new Date(summary.portfolio_start_date);
                        const now = new Date();
                        const years = (now - startDate) / (365.25 * 24 * 60 * 60 * 1000);
                        if (years > 0 && totalCost > 0) {
                            const totalReturn = 1 + (roiPercent / 100);
                            annualizedReturn = (Math.pow(totalReturn, 1 / years) - 1) * 100;
                        }
                    }

                    // Update Return Analysis metrics
                    const gainColor = totalGain >= 0 ? '#00ff88' : '#ff3366';
                    document.getElementById('totalGainValue').innerHTML =
                        `<span style="color: ${gainColor}">${totalGain >= 0 ? '+' : ''}€${Math.round(totalGain).toLocaleString()}</span>`;
                    document.getElementById('roiValue').innerHTML =
                        `<span style="color: ${gainColor}">${roiPercent >= 0 ? '+' : ''}${roiPercent.toFixed(2)}%</span>`;
                    document.getElementById('annualizedReturnValue').innerHTML =
                        `<span style="color: ${gainColor}">${annualizedReturn >= 0 ? '+' : ''}${annualizedReturn.toFixed(2)}%</span>`;
                    document.getElementById('totalCostValue').textContent =
                        '€' + Math.round(totalCost).toLocaleString();
                });

            // Load risk metrics
            fetch('/api/analytics/risk')
                .then(r => r.json())
                .then(risk => {
                    if (risk.error) {
                        document.getElementById('sharpeValue').textContent = 'N/A';
                        document.getElementById('betaValue').textContent = 'N/A';
                        document.getElementById('volValue').textContent = 'N/A';
                        document.getElementById('drawdownValue').textContent = 'N/A';
                        document.getElementById('varValue').textContent = 'N/A';
                        document.getElementById('riskRating').textContent = risk.error;
                        return;
                    }
                    document.getElementById('sharpeValue').textContent = risk.sharpe_ratio.toFixed(2);
                    document.getElementById('betaValue').textContent = risk.beta.toFixed(2);
                    document.getElementById('volValue').textContent =
                        risk.volatility_annual_percent.toFixed(1) + '%';
                    document.getElementById('drawdownValue').textContent =
                        risk.max_drawdown_percent.toFixed(1) + '%';
                    document.getElementById('varValue').textContent =
                        '€' + Math.round(risk.value_at_risk_daily_amount).toLocaleString();
                    document.getElementById('riskRating').textContent = risk.risk_rating;
                });

            loadBenchmarkComparison();
        }

        function loadBenchmarkComparison() {
            const symbol = document.getElementById('benchmarkSelector').value;
            const period = document.getElementById('benchmarkPeriod').value;

            // URL encode the symbol to handle special characters like ^ and .
            const encodedSymbol = encodeURIComponent(symbol);

            fetch(`/api/analytics/benchmark/${encodedSymbol}?days=${period}`)
                .then(r => r.json())
                .then(data => {
                    if (data.error) {
                        document.getElementById('benchmarkComparison').innerHTML =
                            '<p style="color: #ff3366;">' + data.error + '</p>';
                        return;
                    }
                    const color = data.alpha_percent >= 0 ? '#00ff88' : '#ff3366';

                    // Determine period label
                    let periodLabel = '';
                    if (period === '1') periodLabel = '('+t('oneDay')+')';
                    else if (period === '7') periodLabel = '('+t('oneWeek')+')';
                    else if (period === '30') periodLabel = '('+t('oneMonth')+')';
                    else if (period === '90') periodLabel = '('+t('threeMonths')+')';
                    else if (period === '365') periodLabel = '('+t('oneYear')+')';
                    else if (period === 'all') periodLabel = '('+t('allTime')+')';

                    document.getElementById('benchmarkComparison').innerHTML = `
                        <div style="margin-bottom: 12px; color: #a8b2c1; font-size: 14px;">
                            ${t('performanceComparison')} ${periodLabel} - ${data.days} ${t('tradingDays')}
                        </div>
                        <div style="display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 16px;">
                            <div class="metric-box">
                                <label>${t('portfolioGrowth')}</label>
                                <div class="metric-value">${data.portfolio_return_percent.toFixed(2)}%</div>
                                <small style="color: #a8b2c1;">${t('valueChangeOverPeriod')}</small>
                            </div>
                            <div class="metric-box">
                                <label>${data.benchmark_name}</label>
                                <div class="metric-value">${data.benchmark_return_percent.toFixed(2)}%</div>
                                <small style="color: #a8b2c1;">${t('indexChangeOverPeriod')}</small>
                            </div>
                            <div class="metric-box">
                                <label>${t('alpha')}</label>
                                <div class="metric-value" style="color: ${color};">
                                    ${data.alpha_percent >= 0 ? '+' : ''}${data.alpha_percent.toFixed(2)}%
                                </div>
                                <small>${data.outperforming ? t('beatingBenchmark') : t('underperforming')}</small>
                            </div>
                        </div>
                        <div style="margin-top: 12px; color: #6b7280; font-size: 12px;">
                            ${t('benchmarkNote')}
                        </div>
                    `;
                });
        }

        // Phase 1: Dividends Functions
        function loadDividends() {
            // Load metrics
            fetch('/api/dividends/metrics')
                .then(r => r.json())
                .then(metrics => {
                    document.getElementById('divAnnual').textContent =
                        '€' + Math.round(metrics.annual_income).toLocaleString();
                    document.getElementById('divMonthly').textContent =
                        '€' + Math.round(metrics.monthly_average).toLocaleString();
                    document.getElementById('divYield').textContent =
                        metrics.portfolio_yield_percent.toFixed(2) + '%';
                    document.getElementById('divGrowth').textContent =
                        metrics.growth_rate_percent.toFixed(1) + '%';
                });

            // Load calendar
            fetch('/api/dividends/calendar')
                .then(r => r.json())
                .then(calendar => {
                    document.getElementById('dividendCalendar').innerHTML =
                        calendar.length > 0 ? calendar.map(d => `
                            <div class="asset-card">
                                <div>
                                    <strong>${d.asset_name}</strong> (${d.symbol})
                                    <br><small style="color: #a8b2c1;">
                                        Est. ${d.estimated_date} • ${d.confidence} confidence
                                    </small>
                                </div>
                                <div style="text-align: right; color: #00ff88;">
                                    €${d.estimated_amount.toFixed(2)}
                                    <br><small>€${d.amount_per_share.toFixed(4)}/share</small>
                                </div>
                            </div>
                        `).join('') : '<p style="color: #a8b2c1;">No upcoming dividends</p>';
                });

            // Load history
            fetch('/api/dividends/history')
                .then(r => r.json())
                .then(history => {
                    document.getElementById('dividendHistory').innerHTML =
                        history.length > 0 ? history.map(d => `
                            <div class="asset-card">
                                <div>
                                    <strong>${d.symbol}</strong>
                                    <br><small style="color: #a8b2c1;">
                                        ${d.payment_date}
                                    </small>
                                </div>
                                <div style="text-align: right; color: #00ff88;">
                                    €${d.total_amount.toFixed(2)}
                                    <br><small>€${d.amount_per_share.toFixed(4)}/share</small>
                                </div>
                            </div>
                        `).join('') : '<p style="color: #a8b2c1;">No dividend history yet</p>';
                });
        }

        function openAddDividend() {
            const select = document.getElementById('dividendAsset');
            select.innerHTML = allAssets.map(a =>
                `<option value="${a.id}">${a.name} (${a.symbol})</option>`
            ).join('');
            document.getElementById('dividendPaymentDate').value = new Date().toISOString().split('T')[0];
            document.getElementById('addDividendModal').classList.add('show');
        }

        function saveDividend() {
            const assetId = parseInt(document.getElementById('dividendAsset').value);
            const asset = allAssets.find(a => a.id === assetId);

            const data = {
                asset_id: assetId,
                symbol: asset.symbol,
                amount_per_share: parseFloat(document.getElementById('dividendAmountPerShare').value),
                payment_date: document.getElementById('dividendPaymentDate').value,
                ex_date: document.getElementById('dividendExDate').value || null,
                source_country: document.getElementById('dividendCountry').value,
                withholding_tax_rate: parseFloat(document.getElementById('dividendWithholdingRate').value) || 0,
                notes: document.getElementById('dividendNotes').value
            };

            fetch('/api/dividends', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(data)
            })
            .then(r => r.json())
            .then(() => {
                closeModal('addDividendModal');
                showSuccess('Dividend payment added!');
                loadDividends();
            });
        }

        // Phase 1: Allocation Functions
        let typeChart = null;
        let sectorChart = null;
        let geoChart = null;

        function loadAllocation() {
            fetch('/api/analytics/allocation')
                .then(r => r.json())
                .then(data => {
                    if (data.error) {
                        document.getElementById('typeAllocationError').innerHTML =
                            '<p style="color: #ff3366; text-align: center;">' + data.error + '</p>';
                        return;
                    }

                    // Common chart options for pie charts - percentages shown on slices, no click interaction
                    const pieChartOptions = {
                        responsive: true,
                        events: ['mousemove'],  // Disable click events (only hover for tooltip)
                        plugins: {
                            legend: {
                                display: false  // Hide legend entirely
                            },
                            tooltip: {
                                callbacks: {
                                    title: function() {
                                        return '';  // No title
                                    },
                                    label: function(context) {
                                        return context.label;
                                    }
                                }
                            },
                            // Hide labels on pie slices - only show on hover via tooltip
                            datalabels: {
                                display: false
                            }
                        }
                    };

                    // Type allocation pie chart
                    const typeCtx = document.getElementById('typeAllocationChart').getContext('2d');
                    if (typeChart) typeChart.destroy();
                    typeChart = new Chart(typeCtx, {
                        type: 'pie',
                        data: {
                            labels: data.by_type.map(x => x.type + ' (' + x.percent.toFixed(1) + '%)'),
                            datasets: [{
                                data: data.by_type.map(x => x.percent),
                                backgroundColor: ['#00ff88', '#0088ff', '#ff8800', '#ff0088', '#8800ff']
                            }]
                        },
                        options: pieChartOptions
                    });

                    // Sector allocation
                    if (data.by_sector.length > 0) {
                        const sectorCtx = document.getElementById('sectorAllocationChart').getContext('2d');
                        if (sectorChart) sectorChart.destroy();
                        sectorChart = new Chart(sectorCtx, {
                            type: 'pie',
                            data: {
                                labels: data.by_sector.map(x => x.sector + ' (' + x.percent.toFixed(1) + '%)'),
                                datasets: [{
                                    data: data.by_sector.map(x => x.percent),
                                    backgroundColor: ['#00ff88', '#0088ff', '#ff8800', '#ff0088', '#8800ff', '#00ffff']
                                }]
                            },
                            options: pieChartOptions
                        });
                    }

                    // Geographic allocation
                    if (data.by_geography.length > 0) {
                        const geoCtx = document.getElementById('geoAllocationChart').getContext('2d');
                        if (geoChart) geoChart.destroy();
                        geoChart = new Chart(geoCtx, {
                            type: 'pie',
                            data: {
                                labels: data.by_geography.map(x => x.geography + ' (' + x.percent.toFixed(1) + '%)'),
                                datasets: [{
                                    data: data.by_geography.map(x => x.percent),
                                    backgroundColor: ['#00ff88', '#0088ff', '#ff8800', '#ff0088', '#8800ff']
                                }]
                            },
                            options: pieChartOptions
                        });
                    }

                    // Concentration rating
                    document.getElementById('concentrationRating').textContent =
                        data.concentration_rating;
                });
        }

        // Phase 1: Dutch Tax Tools Functions
        function loadBox3Calculator() {
            fetch('/api/tax/box3')
                .then(r => r.json())
                .then(data => {
                    const effectiveColor = data.effective_rate < 1.5 ? '#00ff88' : data.effective_rate < 2.5 ? '#ff8800' : '#ff3366';
                    document.getElementById('box3Results').innerHTML = `
                        <div class="metric-box" style="margin-bottom: 16px;">
                            <label>Total Wealth (January 1)</label>
                            <div class="metric-value">€${Math.round(data.total_wealth).toLocaleString()}</div>
                        </div>
                        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-bottom: 16px;">
                            <div class="metric-box">
                                <label>Tax-Free Allowance</label>
                                <div class="metric-value" style="font-size: 20px;">€${data.tax_free_allowance.toLocaleString()}</div>
                                <small>Heffingsvrij vermogen</small>
                            </div>
                            <div class="metric-box">
                                <label>Taxable Wealth</label>
                                <div class="metric-value" style="font-size: 20px;">€${Math.round(data.taxable_wealth).toLocaleString()}</div>
                                <small>Rendementsgrondslag</small>
                            </div>
                        </div>
                        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 16px;">
                            <div class="metric-box">
                                <label>Deemed Return</label>
                                <div class="metric-value" style="font-size: 20px;">€${Math.round(data.deemed_return).toLocaleString()}</div>
                                <small>Voordeel uit sparen en beleggen</small>
                            </div>
                            <div class="metric-box">
                                <label>Estimated Box 3 Tax</label>
                                <div class="metric-value" style="font-size: 24px; color: ${effectiveColor};">€${Math.round(data.estimated_tax).toLocaleString()}</div>
                                <small>${data.effective_rate.toFixed(2)}% of total wealth</small>
                            </div>
                        </div>
                        ${data.brackets && data.brackets.length > 0 ? `
                            <div style="margin-top: 16px; padding: 12px; background: #1e2530; border-radius: 8px;">
                                <strong>Bracket Breakdown:</strong>
                                ${data.brackets.map(b => `
                                    <div style="margin-top: 8px;">
                                        <small>${b.name}: €${Math.round(b.amount).toLocaleString()} × ${(b.rate*100).toFixed(2)}% = €${Math.round(b.deemed_return).toLocaleString()}</small>
                                    </div>
                                `).join('')}
                            </div>
                        ` : ''}
                        <p style="color: #a8b2c1; margin-top: 16px; font-size: 12px;"><em>${data.note}</em></p>
                    `;
                });
        }

        function createBox3Snapshot() {
            const year = parseInt(document.getElementById('snapshotYear').value);
            fetch('/api/tax/box3/snapshot', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({year: year})
            })
            .then(r => r.json())
            .then(data => {
                if (data.error) {
                    document.getElementById('snapshotResult').innerHTML =
                        `<p style="color: #ff3366;">${data.error}</p>`;
                } else {
                    document.getElementById('snapshotResult').innerHTML =
                        `<p style="color: #00ff88;">[SUCCESS] Snapshot created for January 1, ${year}</p>
                         <p style="color: #a8b2c1;">Wealth: €${Math.round(data.total_wealth).toLocaleString()} | Estimated tax: €${Math.round(data.estimated_tax).toLocaleString()}</p>`;
                    showSuccess(`Box 3 snapshot created for ${year}`);
                }
            });
        }

        function loadDividendTaxSummary() {
            const year = parseInt(document.getElementById('dividendTaxYear').value);
            fetch(`/api/tax/dividends/${year}`)
                .then(r => r.json())
                .then(data => {
                    document.getElementById('dividendTaxSummary').innerHTML = `
                        <div class="metric-box" style="margin-bottom: 16px;">
                            <label>Total Dividend Income ${data.year}</label>
                            <div class="metric-value">€${Math.round(data.total_gross_dividends).toLocaleString()}</div>
                            <small>Tax withheld: €${Math.round(data.total_tax_withheld).toLocaleString()} | Net received: €${Math.round(data.total_net_received).toLocaleString()}</small>
                        </div>
                        ${data.by_country.length > 0 ? data.by_country.map(c => `
                            <div class="asset-card">
                                <div>
                                    <strong>${c.country}</strong>
                                    <br><small style="color: #a8b2c1;">
                                        ${c.payment_count} payment${c.payment_count > 1 ? 's' : ''}
                                        • ${c.effective_rate.toFixed(1)}% withheld
                                    </small>
                                </div>
                                <div style="text-align: right;">
                                    Gross: €${c.gross_dividends.toFixed(2)}
                                    <br><small style="color: #ff8800;">Tax: €${c.tax_withheld.toFixed(2)}</small>
                                    <br><small style="color: #00ff88;">Net: €${c.net_received.toFixed(2)}</small>
                                </div>
                            </div>
                        `).join('') : '<p style="color: #a8b2c1;">No dividend payments for this year</p>'}
                        <p style="color: #a8b2c1; margin-top: 16px; font-size: 12px;"><em>${data.note}</em></p>
                    `;
                });
        }

        function downloadTaxReport() {
            const year = document.getElementById('taxYear').value;
            window.location.href = `/api/export/tax-report/${year}`;
        }

        // Restore last active tab from URL hash or localStorage
        // URL hash takes priority (e.g. #dashboard, #charts)
        const hashTab = window.location.hash.replace('#', '');
        const validTabs = ['dashboard', 'charts', 'dividends', 'transactions', 'planning', 'alerts', 'settings'];
        const savedTab = (hashTab && validTabs.includes(hashTab)) ? hashTab
            : localStorage.getItem('activeTab') || 'dashboard';
        switchView(savedTab);
    </script>

    <!-- CSV Import Modal -->
    <div class="modal" id="csvImportModal">
        <div class="modal-content">
            <h2 style="margin-bottom: 20px;" data-i18n="importT212Csv">Import Trading 212 CSV</h2>
            <p style="color: #a8b2c1; margin-bottom: 16px;" data-i18n="csvInstructions">
                Download your transaction history CSV from Trading 212 and paste its contents below.
                This will backfill your portfolio history from your first trade.
            </p>
            <div class="form-group">
                <label data-i18n="csvContent">CSV Content</label>
                <textarea id="csvContent" rows="10" style="width: 100%; padding: 12px; background: #1e2530; border: 1px solid #2a3441; border-radius: 8px; color: white; font-family: monospace; font-size: 12px;" data-i18n-placeholder="csvPlaceholder" placeholder="Paste your Trading 212 CSV content here..."></textarea>
            </div>
            <div style="display: flex; gap: 12px; margin-top: 20px;">
                <button class="btn" onclick="importCSV()" style="flex: 1;" data-i18n="importCsvBtn">Import & Backfill</button>
                <button class="btn" onclick="closeModal('csvImportModal')" style="flex: 1; background: #2a3441;" data-i18n="cancel">Cancel</button>
            </div>
        </div>
    </div>

    <script>
    // Language Translation System - runs after page loads
    (function() {
        var tabNames = {
            nl: ['Dashboard', 'Grafieken & Geschiedenis', 'Inkomen & Dividend', 'Transacties', 'Doelen & Planning', 'Meldingen', 'Instellingen'],
            en: ['Dashboard', 'Charts & History', 'Income & Dividends', 'Transactions', 'Goals & Planning', 'Alerts', 'Settings']
        };

        function applyLang(lang) {
            currentLang = lang;
            localStorage.setItem('appLanguage', lang);

            // Apply all data-i18n translations
            applyTranslations();

            // Apply tab names
            var tabs = tabNames[lang] || tabNames.en;
            var tabEls = document.querySelectorAll('.tabs .tab');
            for (var i = 0; i < tabEls.length && i < tabs.length; i++) {
                tabEls[i].textContent = tabs[i];
            }

            // Re-render the currently active view's dynamic content
            try {
                var activeView = document.querySelector('.view.active');
                if (activeView) {
                    var viewId = activeView.id;
                    if (viewId === 'dashboardView') { loadData(); loadAnalytics(); }
                    else if (viewId === 'chartsView') { loadCharts(); }
                    else if (viewId === 'dividendsView') { loadDividends(); }
                    else if (viewId === 'transactionsView') { loadTransactions(); }
                    else if (viewId === 'planningView') { loadGoals(); }
                    else if (viewId === 'alertsView') { loadAlerts(); }
                    else if (viewId === 'settingsView') { /* static content, applyTranslations covers it */ }
                }
            } catch(e) { console.warn('Error re-rendering on language switch:', e); }
        }

        var savedLang = localStorage.getItem('appLanguage') || 'nl';
        currentLang = savedLang;
        var sel = document.getElementById('langSelect');
        if (sel) {
            sel.value = savedLang;
            sel.onchange = function() { applyLang(this.value); };
        }
        applyLang(savedLang);
    })();
    </script>

</body>
</html>
"""

class Handler(BaseHTTPRequestHandler):
    def get_session_id(self):
        """Extract session ID from cookie"""
        cookie_header = self.headers.get('Cookie')
        if not cookie_header:
            return None

        # Parse cookies
        cookies = {}
        for cookie in cookie_header.split(';'):
            cookie = cookie.strip()
            if '=' in cookie:
                name, value = cookie.split('=', 1)
                cookies[name] = value

        return cookies.get('wealthsync_session')

    def get_current_user(self):
        """Get current user_id from session, returns None if not authenticated"""
        # Testing mode bypass - return default user without requiring login
        if TESTING_MODE:
            return DEFAULT_TEST_USER_ID

        session_id = self.get_session_id()
        if not session_id:
            return None

        # Check in-memory sessions first
        if session_id in sessions:
            return sessions[session_id]

        # If not in memory, check database (for persistence across restarts)
        user_id = get_user_from_session(session_id)
        if user_id:
            # Cache in memory for faster subsequent requests
            sessions[session_id] = user_id
        return user_id

    def require_auth(self):
        """Check if user is authenticated, redirect to login if not"""
        # Testing mode bypass - always authenticated
        if TESTING_MODE:
            return True
        user_id = self.get_current_user()
        return user_id is not None

    def check_auth(self):
        """Legacy method for backwards compatibility with existing code"""
        # For PUT/DELETE that still use basic auth, keep the old logic
        correct_password = os.environ.get('WEALTHSYNC_PASSWORD', 'admin')
        auth_header = self.headers.get('Authorization')
        if auth_header is None:
            return False
        try:
            auth_type, auth_string = auth_header.split(' ', 1)
            if auth_type.lower() != 'basic':
                return False
            decoded = base64.b64decode(auth_string).decode('utf-8')
            username, password = decoded.split(':', 1)
            return password == correct_password
        except:
            return False

    def do_GET(self):
        from urllib.parse import urlparse, parse_qs, unquote

        # Serve login and register pages without authentication
        if self.path == '/login':
            self.send_response(200)
            self.send_header('Content-type', 'text/html')
            self.end_headers()
            self.wfile.write(LOGIN_HTML.encode())
            return
        elif self.path == '/register':
            self.send_response(200)
            self.send_header('Content-type', 'text/html')
            self.end_headers()
            self.wfile.write(REGISTER_HTML.encode())
            return

        # Check authentication for all other pages
        if not self.require_auth():
            # Redirect to login page
            self.send_response(302)
            self.send_header('Location', '/login')
            self.end_headers()
            return

        # User is authenticated, get user_id
        user_id = self.get_current_user()

        # Serve the app
        if self.path == '/':
            self.send_response(200)
            self.send_header('Content-type', 'text/html')
            self.end_headers()
            self.wfile.write(HTML.encode())
        elif self.path == '/manifest.json':
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(MANIFEST.encode())
        elif self.path == '/api/portfolio':
            assets = get_assets(user_id)
            summary = calculate_summary(assets)
            rebalancing = calculate_rebalancing_suggestions(assets, summary)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({
                'assets': assets,
                'summary': summary,
                'rebalancing': rebalancing
            }).encode())
        elif self.path == '/api/assets':
            assets = get_assets(user_id)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(assets).encode())
        elif self.path == '/api/connections':
            connections = get_api_connections()
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(connections).encode())
        elif self.path.startswith('/api/history'):
            parsed = urlparse(self.path)
            params = parse_qs(parsed.query)
            days = int(params.get('days', [30])[0])
            history = get_portfolio_history(days, user_id)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(history).encode())
        elif self.path == '/api/alerts':
            alerts = get_price_alerts(user_id)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(alerts).encode())
        elif self.path == '/api/transactions':
            parsed = urlparse(self.path)
            params = parse_qs(parsed.query)
            asset_id = params.get('asset_id', [None])[0]
            transactions = get_transactions(asset_id=asset_id, limit=100, user_id=user_id)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(transactions).encode())
        elif self.path == '/api/realized-gains':
            data = get_realized_gains(user_id)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())
        elif self.path.startswith('/api/performance/'):
            asset_id = int(self.path.split('/')[-1])
            performance = calculate_asset_performance(asset_id)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(performance).encode())
        elif self.path.startswith('/api/asset-history/'):
            asset_id = int(self.path.split('/')[-1])
            history = get_asset_price_history(asset_id, days=90)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(history).encode())
        elif self.path == '/api/goals':
            goals = get_goals(user_id)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(goals).encode())
        elif self.path == '/api/correlation':
            correlations = calculate_correlation_matrix()
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(correlations).encode())
        elif self.path == '/api/brokers':
            brokers = get_broker_list()
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(brokers).encode())

        # PHASE 1: Analytics & Insights API Endpoints
        elif self.path == '/api/analytics/returns':
            mwr = calculate_money_weighted_return()
            twr = calculate_time_weighted_return()
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'mwr': mwr, 'twr': twr}).encode())

        elif self.path == '/api/analytics/risk':
            risk = calculate_portfolio_risk_metrics(user_id=user_id)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(risk).encode())

        elif self.path == '/api/dividends/metrics':
            metrics = calculate_dividend_metrics()
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(metrics).encode())

        elif self.path == '/api/dividends/calendar':
            calendar = get_dividend_calendar()
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(calendar).encode())

        elif self.path == '/api/dividends/history':
            conn = sqlite3.connect(get_db_path())
            c = conn.cursor()
            c.execute('''SELECT d.id, d.asset_id, d.symbol, d.amount_per_share,
                                d.total_amount, d.payment_date, d.ex_dividend_date,
                                d.notes, a.name as asset_name
                         FROM dividend_payments d
                         LEFT JOIN assets a ON d.asset_id = a.id
                         ORDER BY d.payment_date DESC LIMIT 100''')
            dividends = []
            for row in c.fetchall():
                dividends.append({
                    'id': row[0], 'asset_id': row[1], 'symbol': row[2],
                    'amount_per_share': row[3], 'total_amount': row[4],
                    'payment_date': row[5], 'ex_dividend_date': row[6],
                    'notes': row[7], 'asset_name': row[8]
                })
            conn.close()
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(dividends).encode())

        elif self.path == '/api/analytics/allocation':
            allocation = calculate_portfolio_allocation()
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(allocation).encode())

        elif self.path.startswith('/api/analytics/benchmark/'):
            # Parse URL to get symbol and days parameter
            parsed = urlparse(self.path)
            path_parts = parsed.path.split('/')
            symbol = unquote(path_parts[-1]) if len(path_parts) > 0 and path_parts[-1] else '^GSPC'

            # Get days parameter from query string
            query_params = parse_qs(parsed.query)
            days_param = query_params.get('days', ['365'])[0]

            # Handle "all" time period
            if days_param == 'all':
                days = 99999  # Large number to get all available data
            else:
                days = int(days_param)

            comparison = compare_to_benchmark(symbol, days, user_id)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(comparison).encode())

        elif self.path == '/api/tax/box3':
            # Dutch Box 3 wealth tax calculation
            tax_calc = calculate_box3_tax()
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(tax_calc).encode())

        elif self.path.startswith('/api/tax/box3/'):
            # Box 3 calculation for specific year
            year = int(self.path.split('/')[-1])
            tax_calc = calculate_box3_tax(year)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(tax_calc).encode())

        elif self.path.startswith('/api/tax/dividends/'):
            # Dividend withholding tax summary for specific year
            year = int(self.path.split('/')[-1])
            summary = get_dividend_withholding_summary(year)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(summary).encode())

        elif self.path.startswith('/api/export/tax-report/'):
            year = int(self.path.split('/')[-1])
            csv_data = export_tax_report_csv(year)
            self.send_response(200)
            self.send_header('Content-Type', 'text/csv')
            self.send_header('Content-Disposition', f'attachment; filename=tax_report_{year}.csv')
            self.end_headers()
            self.wfile.write(csv_data.encode())

        else:
            self.send_response(404)
            self.end_headers()
    
    def do_POST(self):
        # Authentication API endpoints (no auth required)
        if self.path == '/api/auth/login':
            length = int(self.headers['Content-Length'])
            data = json.loads(self.rfile.read(length))
            result = authenticate_user(data['username'], data['password'])

            if result['success']:
                # Create session
                session_id = generate_session_id()
                sessions[session_id] = result['user_id']

                # Save session to database for persistence
                save_session_to_db(session_id, result['user_id'])

                # Send response with cookie
                self.send_response(200)
                self.send_header('Content-type', 'application/json')
                self.send_header('Set-Cookie', f'wealthsync_session={session_id}; Path=/; HttpOnly; Max-Age=2592000')
                self.end_headers()
                self.wfile.write(json.dumps(result).encode())
            else:
                self.send_response(401)
                self.send_header('Content-type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(result).encode())
            return

        elif self.path == '/api/auth/register':
            length = int(self.headers['Content-Length'])
            data = json.loads(self.rfile.read(length))
            result = create_user(data['username'], data['password'], data.get('email'))

            if result['success']:
                # Create session automatically after registration
                session_id = generate_session_id()
                sessions[session_id] = result['user_id']

                # Save session to database for persistence
                save_session_to_db(session_id, result['user_id'])

                # Send response with cookie
                self.send_response(200)
                self.send_header('Content-type', 'application/json')
                self.send_header('Set-Cookie', f'wealthsync_session={session_id}; Path=/; HttpOnly; Max-Age=2592000')
                self.end_headers()
                self.wfile.write(json.dumps(result).encode())
            else:
                self.send_response(400)
                self.send_header('Content-type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(result).encode())
            return

        elif self.path == '/api/auth/logout':
            session_id = self.get_session_id()
            if session_id and session_id in sessions:
                del sessions[session_id]

            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.send_header('Set-Cookie', 'wealthsync_session=; Path=/; HttpOnly; Max-Age=0')
            self.end_headers()
            self.wfile.write(json.dumps({'success': True}).encode())
            return

        elif self.path == '/api/auth/check':
            user_id = self.get_current_user()
            if user_id:
                # Get user info
                conn = sqlite3.connect(get_db_path())
                c = conn.cursor()
                c.execute('SELECT id, username, email FROM users WHERE id = ?', (user_id,))
                user = c.fetchone()
                conn.close()

                if user:
                    self.send_response(200)
                    self.send_header('Content-type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        'authenticated': True,
                        'user_id': user[0],
                        'username': user[1],
                        'email': user[2]
                    }).encode())
                    return

            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'authenticated': False}).encode())
            return

        # All other endpoints require authentication
        if not self.require_auth():
            self.send_response(401)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'error': 'Authentication required'}).encode())
            return

        user_id = self.get_current_user()

        # Existing API endpoints
        if self.path == '/api/update-all':
            results = update_all_prices()
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(results).encode())
        elif self.path == '/api/update-crypto':
            updated = update_crypto_prices()
            save_portfolio_snapshot(user_id)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'success': True, 'updated': updated}).encode())
        elif self.path == '/api/assets':
            try:
                length = int(self.headers['Content-Length'])
                data = json.loads(self.rfile.read(length))
                print(f"[INFO] Adding asset: {data.get('name')} ({data.get('symbol')})")
                add_asset(data['name'], data['symbol'], data['type'], data['amount'],
                         data['value'], data.get('purchase_price', 0), data.get('notes', ''), user_id)
                print(f"[SUCCESS] Asset saved successfully")
                self.send_response(200)
                self.send_header('Content-type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': True}).encode())
            except Exception as e:
                print(f"[ERROR] Error saving asset: {e}")
                self.send_response(500)
                self.send_header('Content-type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': str(e)}).encode())
        elif self.path == '/api/alerts':
            length = int(self.headers['Content-Length'])
            data = json.loads(self.rfile.read(length))
            add_price_alert(data['asset_id'], data['symbol'], data['target_price'], data['condition'], user_id)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'success': True}).encode())
        elif self.path == '/api/connect':
            length = int(self.headers['Content-Length'])
            data = json.loads(self.rfile.read(length))
            result = test_api_connection(data['platform'], data['api_key'], data.get('api_secret'))
            if result['success']:
                save_api_connection(data['platform'], data['api_key'], data.get('api_secret'))
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(result).encode())
        elif self.path == '/api/disconnect':
            length = int(self.headers['Content-Length'])
            data = json.loads(self.rfile.read(length))
            disconnect_api(data['platform'])
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'success': True}).encode())
        elif self.path == '/api/sync-all':
            results = {
                'trading212': sync_trading212(),
                'bitvavo': sync_bitvavo()
            }
            save_portfolio_snapshot(user_id)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(results).encode())
        elif self.path == '/api/backfill-history':
            result = backfill_trading212_history()
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(result).encode())
        elif self.path == '/api/backfill-missing':
            result = backfill_missing_history(user_id=user_id)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(result).encode())
        elif self.path == '/api/import-csv':
            length = int(self.headers['Content-Length'])
            data = json.loads(self.rfile.read(length))
            csv_content = data.get('csv_content', '')
            result = import_trading212_csv(csv_content)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(result).encode())
        elif self.path == '/api/transactions':
            length = int(self.headers['Content-Length'])
            data = json.loads(self.rfile.read(length))
            add_transaction(
                data.get('asset_id'),
                data['type'],
                data.get('symbol'),
                data.get('quantity'),
                data.get('price_per_unit'),
                data['total_value'],
                data.get('currency', 'EUR'),
                data.get('fees', 0),
                data.get('notes', ''),
                data['transaction_date'],
                user_id
            )
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'success': True}).encode())
        elif self.path == '/api/goals':
            length = int(self.headers['Content-Length'])
            data = json.loads(self.rfile.read(length))
            add_goal(data['name'], data['target_amount'], data.get('target_date'), user_id)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'success': True}).encode())
        elif self.path == '/api/retirement/calculate':
            length = int(self.headers['Content-Length'])
            data = json.loads(self.rfile.read(length))
            result = calculate_retirement(
                data['current_age'],
                data['retirement_age'],
                data['current_savings'],
                data['monthly_contribution'],
                data['expected_return']
            )
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(result).encode())
        elif self.path == '/api/retirement/required-contribution':
            length = int(self.headers['Content-Length'])
            data = json.loads(self.rfile.read(length))
            result = calculate_required_contribution(
                data['current_age'],
                data['target_age'],
                data.get('current_savings', 0),
                data['target_amount'],
                data['expected_return']
            )
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(result).encode())

        # PHASE 1: New POST endpoints
        elif self.path == '/api/dividends':
            length = int(self.headers['Content-Length'])
            data = json.loads(self.rfile.read(length))
            add_dividend_payment(
                data['asset_id'], data['symbol'], data['amount_per_share'],
                data['payment_date'], data.get('ex_date'),
                data.get('total_amount'), data.get('notes'),
                data.get('source_country', 'NL'),
                data.get('withholding_tax_rate', 0),
                data.get('withholding_tax_amount', 0)
            )
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'success': True}).encode())

        elif self.path == '/api/benchmarks/sync':
            update_benchmark_prices()
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'success': True}).encode())

        elif self.path == '/api/tax/box3/snapshot':
            # Create January 1st Box 3 snapshot
            length = int(self.headers['Content-Length'])
            data = json.loads(self.rfile.read(length))
            year = data.get('year', datetime.now().year)
            result = create_january_1_snapshot(year)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(result).encode())

        else:
            self.send_response(404)
            self.end_headers()

    def do_PUT(self):
        # Require authentication for PUT requests
        if not self.require_auth():
            self.send_response(401)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'error': 'Authentication required'}).encode())
            return

        user_id = self.get_current_user()

        if self.path.startswith('/api/assets/'):
            asset_id = int(self.path.split('/')[-1])
            length = int(self.headers['Content-Length'])
            data = json.loads(self.rfile.read(length))
            update_asset(asset_id, data['name'], data['symbol'], data['type'],
                        data['amount'], data['value'], data.get('purchase_price', 0),
                        data.get('notes', ''), user_id)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'success': True}).encode())
        elif self.path.startswith('/api/goals/'):
            goal_id = int(self.path.split('/')[-1])
            length = int(self.headers['Content-Length'])
            data = json.loads(self.rfile.read(length))
            update_goal(goal_id, data.get('name'), data.get('target_amount'),
                       data.get('target_date'), data.get('status'), user_id)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'success': True}).encode())
        else:
            self.send_response(404)
            self.end_headers()

    def do_DELETE(self):
        # Require authentication for DELETE requests
        if not self.require_auth():
            self.send_response(401)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'error': 'Authentication required'}).encode())
            return

        user_id = self.get_current_user()

        if self.path.startswith('/api/assets/'):
            asset_id = int(self.path.split('/')[-1])
            delete_asset(asset_id, user_id)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'success': True}).encode())
        elif self.path.startswith('/api/alerts/'):
            alert_id = int(self.path.split('/')[-1])
            delete_price_alert(alert_id)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'success': True}).encode())
        elif self.path.startswith('/api/goals/'):
            goal_id = int(self.path.split('/')[-1])
            delete_goal(goal_id)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'success': True}).encode())
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        return

# Automatic sync scheduler
def auto_sync_scheduler():
    """Background thread that runs automatic syncs every 1 hour"""
    print("Auto-sync scheduler started (runs every 1 hour)")
    while True:
        time.sleep(60 * 60)  # Sleep for 1 hour
        try:
            print("\nRunning automatic sync...")
            update_all_prices()
            update_benchmark_prices()  # PHASE 1: Update benchmark data
            sync_trading212()
            sync_bitvavo()
            create_portfolio_snapshot()  # PHASE 1: Daily snapshot for TWR calculation
            print("Automatic sync completed\n")
        except Exception as e:
            print(f"Auto-sync error: {e}\n")

if __name__ == '__main__':
    # Get port from environment variable (for cloud deployment) or use 8000 for local
    port = int(os.environ.get('PORT', 8000))
    # Bind to 0.0.0.0 for cloud deployment (accepts external connections)
    host = '0.0.0.0'

    print("\n" + "="*60)
    print("WealthSync")
    print("="*60)
    print(f"Server: http://{host}:{port}")
    print("Features:")
    print("   - Real-time price updates (Stocks, Crypto, Commodities)")
    print("   - Trading 212 & Bitvavo API integration")
    print("   - Interactive portfolio charts")
    print("   - Price alerts & rebalancing suggestions")
    print("   - Automatic syncs every 5 minutes")
    print("   - No login required (single user mode)")
    print("="*60 + "\n")

    # Initialize database
    init_db()

    # Populate sector and geography for existing assets
    print("Checking asset metadata...")
    populate_missing_sector_geography()

    # Initialize benchmark historical data (one-time, on first run)
    print("Checking benchmark data...")
    initialize_benchmark_history()

    # Backfill missing history in background (fills gaps from server downtime)
    def startup_backfill():
        try:
            print("Checking for missing portfolio history...")
            result = backfill_missing_history(user_id=DEFAULT_TEST_USER_ID)
            if result.get('backfilled', 0) > 0:
                print(f"[BACKFILL] Automatically filled {result['backfilled']} missing days on startup")
        except Exception as e:
            print(f"[BACKFILL] Error during startup backfill: {e}")
        try:
            time.sleep(2)  # Wait for portfolio backfill DB connection to fully release
            print("Checking for missing benchmark history...")
            backfill_missing_benchmark_history()
        except Exception as e:
            print(f"[BENCHMARK] Error during startup backfill: {e}")
    backfill_thread = threading.Thread(target=startup_backfill, daemon=True)
    backfill_thread.start()

    # Start auto-sync scheduler in background
    sync_thread = threading.Thread(target=auto_sync_scheduler, daemon=True)
    sync_thread.start()

    try:
        server = HTTPServer((host, port), Handler)
        print(f"Listening on {host}:{port}...\n")
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n\nServer stopped\n")