import ccxt.async_support as ccxt
import asyncio
from datetime import datetime
from typing import Dict, List, Optional
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

class TradingBot:
    def __init__(self, exchange_id: str, api_key: str, api_secret: str, use_testnet: bool = True):
        self.exchange = getattr(ccxt, exchange_id)({
            'apiKey': api_key,
            'secret': api_secret,
            'enableRateLimit': True,
            'options': {'defaultType': 'spot'}
        })
        if use_testnet and exchange_id == 'binance':
            self.exchange.set_sandbox_mode(True)  # Use testnet
        self.use_testnet = use_testnet
        
        # Trading parameters (configurable)
        self.buy_threshold = 2.0          # % increase from low to trigger buy
        self.sell_threshold = 3.0          # % profit/loss to trigger sell
        self.trade_amount_percent = 25.0   # % of balance per trade
        self.max_positions = 3              # concurrent positions
        
        # State
        self.balance = 0.0
        self.initial_balance = 0.0
        self.positions = {}                 # symbol -> position dict
        self.monitored_tokens = {}           # symbol -> {'lowest': price, 'highest': price}
        self.trade_history = []
        self.stats = {'total_trades': 0, 'winning_trades': 0, 'losing_trades': 0}
        self.is_running = False
        self.task = None

    async def initialize(self):
        """Fetch initial balance and set up"""
        await self.exchange.load_markets()
        balance_info = await self.exchange.fetch_balance()
        self.balance = balance_info['total'].get('USDT', 0)
        self.initial_balance = self.balance
        logger.info(f"Initialized with balance: {self.balance} USDT")

    async def fetch_tickers(self, symbols: List[str]) -> List[Dict]:
        """Fetch current prices for given symbols"""
        tickers = []
        for symbol in symbols:
            try:
                ticker = await self.exchange.fetch_ticker(symbol)
                tickers.append({
                    'symbol': symbol.replace('/', ''),
                    'currentPrice': ticker['last'],
                    'bid': ticker['bid'],
                    'ask': ticker['ask'],
                    'volume': ticker['baseVolume'],
                    'timestamp': ticker['timestamp']
                })
            except Exception as e:
                logger.error(f"Error fetching {symbol}: {e}")
        return tickers

    def update_monitoring(self, tokens: List[Dict]) -> List[Dict]:
        """Update highs/lows and generate signals (same logic as your JS)"""
        signals = []
        for token in tokens:
            symbol = token['symbol']
            # Ensure monitored
            if symbol not in self.monitored_tokens:
                self.monitored_tokens[symbol] = {
                    'lowest': token['currentPrice'],
                    'highest': token['currentPrice']
                }
            mon = self.monitored_tokens[symbol]
            # Update extremes
            if token['currentPrice'] > mon['highest']:
                mon['highest'] = token['currentPrice']
            if token['currentPrice'] < mon['lowest']:
                mon['lowest'] = token['currentPrice']
            
            if symbol in self.positions:
                # Check sell signal
                pos = self.positions[symbol]
                profit_pct = (token['currentPrice'] - pos['buyPrice']) / pos['buyPrice'] * 100
                if profit_pct >= self.sell_threshold or profit_pct <= -self.sell_threshold:
                    signals.append({
                        'type': 'sell',
                        'token': token,
                        'reason': 'Target profit' if profit_pct >= 0 else 'Stop loss'
                    })
            else:
                # Check buy signal: price increased from lowest by buy_threshold %
                increase_from_low = (token['currentPrice'] - mon['lowest']) / mon['lowest'] * 100
                if increase_from_low >= self.buy_threshold and len(self.positions) < self.max_positions:
                    signals.append({
                        'type': 'buy',
                        'token': token,
                        'reason': f"Price increased {increase_from_low:.2f}% from low"
                    })
        return signals

    async def execute_buy(self, token: Dict, reason: str) -> Dict:
        """Place a market buy order"""
        symbol_with_slash = token['symbol'] + '/USDT'
        trade_amount = self.balance * (self.trade_amount_percent / 100)
        if self.balance < trade_amount or trade_amount < 10:
            return {'success': False, 'message': 'Insufficient balance'}
        
        try:
            # For testnet, use limit orders if needed; here market order
            order = await self.exchange.create_market_buy_order(symbol_with_slash, trade_amount / token['currentPrice'])
            amount = order['filled'] if 'filled' in order else (trade_amount / token['currentPrice'])
            self.positions[token['symbol']] = {
                'symbol': token['symbol'],
                'amount': amount,
                'buyPrice': token['currentPrice'],
                'buyTime': datetime.now().isoformat(),
                'orderId': order['id']
            }
            self.balance -= trade_amount
            trade = {
                'id': order['id'],
                'type': 'buy',
                'symbol': token['symbol'],
                'price': token['currentPrice'],
                'amount': amount,
                'total': trade_amount,
                'time': datetime.now().isoformat(),
                'reason': reason,
                'fee': order.get('fee')
            }
            self.trade_history.insert(0, trade)
            self.stats['total_trades'] += 1
            # Reset monitoring
            self.monitored_tokens[token['symbol']]['lowest'] = token['currentPrice']
            self.monitored_tokens[token['symbol']]['highest'] = token['currentPrice']
            logger.info(f"BUY {token['symbol']} at {token['currentPrice']}")
            return {'success': True, 'trade': trade}
        except Exception as e:
            logger.error(f"Buy failed: {e}")
            return {'success': False, 'message': str(e)}

    async def execute_sell(self, token: Dict, reason: str) -> Dict:
        """Place a market sell order"""
        symbol = token['symbol']
        if symbol not in self.positions:
            return {'success': False, 'message': 'No position'}
        pos = self.positions[symbol]
        symbol_with_slash = symbol + '/USDT'
        try:
            order = await self.exchange.create_market_sell_order(symbol_with_slash, pos['amount'])
            sell_value = order['cost'] if 'cost' in order else (pos['amount'] * token['currentPrice'])
            profit = sell_value - (pos['amount'] * pos['buyPrice'])
            profit_pct = (profit / (pos['amount'] * pos['buyPrice'])) * 100
            self.balance += sell_value
            del self.positions[symbol]
            trade = {
                'id': order['id'],
                'type': 'sell',
                'symbol': symbol,
                'price': token['currentPrice'],
                'amount': pos['amount'],
                'total': sell_value,
                'buyPrice': pos['buyPrice'],
                'profit': profit,
                'profitPercent': profit_pct,
                'time': datetime.now().isoformat(),
                'reason': reason,
                'fee': order.get('fee')
            }
            self.trade_history.insert(0, trade)
            self.stats['total_trades'] += 1
            if profit > 0:
                self.stats['winning_trades'] += 1
            else:
                self.stats['losing_trades'] += 1
            # Reset monitoring
            self.monitored_tokens[symbol]['lowest'] = token['currentPrice']
            self.monitored_tokens[symbol]['highest'] = token['currentPrice']
            logger.info(f"SELL {symbol} at {token['currentPrice']} profit {profit_pct:.2f}%")
            return {'success': True, 'trade': trade}
        except Exception as e:
            logger.error(f"Sell failed: {e}")
            return {'success': False, 'message': str(e)}

    async def trading_loop(self, symbols: List[str], interval_seconds: int = 10):
        """Main loop: fetch prices, update monitoring, execute signals"""
        while self.is_running:
            try:
                tokens = await self.fetch_tickers(symbols)
                signals = self.update_monitoring(tokens)
                for sig in signals:
                    if sig['type'] == 'buy':
                        await self.execute_buy(sig['token'], sig['reason'])
                    else:
                        await self.execute_sell(sig['token'], sig['reason'])
                # Broadcast status via WebSocket (will be handled in main)
                await asyncio.sleep(interval_seconds)
            except Exception as e:
                logger.error(f"Loop error: {e}")
                await asyncio.sleep(30)

    async def start(self, symbols: List[str]):
        if not self.is_running:
            self.is_running = True
            self.task = asyncio.create_task(self.trading_loop(symbols))
            logger.info("Bot started")

    async def stop(self):
        self.is_running = False
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
        logger.info("Bot stopped")

    async def close(self):
        await self.exchange.close()

    def get_status(self):
        """Return current status for API"""
        return {
            'balance': self.balance,
            'initial_balance': self.initial_balance,
            'positions': list(self.positions.values()),
            'stats': self.stats,
            'is_running': self.is_running,
            'parameters': {
                'buy_threshold': self.buy_threshold,
                'sell_threshold': self.sell_threshold,
                'trade_amount_percent': self.trade_amount_percent,
                'max_positions': self.max_positions
            }
        }