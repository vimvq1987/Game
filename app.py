import os, random, string, datetime
from flask import Flask, render_template, request, session, redirect, url_for
from flask_socketio import SocketIO, emit, join_room
from flask_sqlalchemy import SQLAlchemy
from itertools import combinations

app = Flask(__name__)
app.config['SECRET_KEY'] = 'tala_ultimate_pro_2026'
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///tala.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

db = SQLAlchemy(app)
socketio = SocketIO(app, cors_allowed_origins="*", async_mode=None)

# --- DATABASE MODELS ---
class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(50), unique=True, nullable=False)
    balance = db.Column(db.Integer, default=0) # Scores start at 0
    total_wins = db.Column(db.Integer, default=0)

with app.app_context():
    db.create_all()

rooms = {}

# --- PHỎM (MELD) LOGIC ---
def get_card_val(r):
    m = {'A': 1, 'J': 11, 'Q': 12, 'K': 13}
    return int(m.get(r, r))

def create_deck():
    suits = ['♥', '♦', '♣', '♠']
    ranks = ['A', '2', '3', '4', '5', '6', '7', '8', '9', '10', 'J', 'Q', 'K']
    deck = [{'rank': r, 'suit': s, 'color': 'red' if s in ['♥', '♦'] else 'black'} for s in suits for r in ranks]
    random.shuffle(deck)
    return deck

def is_valid_eat(hand, card):
    """Only allow eating if it completes a Phom."""
    same_rank = [c for c in hand if c['rank'] == card['rank']]
    if len(same_rank) >= 2: return True
    same_suit = [c for c in hand if c['suit'] == card['suit']]
    val = get_card_val(card['rank'])
    vals = sorted([get_card_val(c['rank']) for c in same_suit])
    if (val-1 in vals and val-2 in vals) or (val-1 in vals and val+1 in vals) or (val+1 in vals and val+2 in vals):
        return True
    return False

def get_all_possible_phoms(hand):
    possible = []
    ranks = {}
    for c in hand: ranks.setdefault(c['rank'], []).append(c)
    for r in ranks:
        if len(ranks[r]) >= 3:
            for i in range(3, len(ranks[r]) + 1):
                for combo in combinations(ranks[r], i): possible.append(list(combo))
    suits = {}
    for c in hand: suits.setdefault(c['suit'], []).append(c)
    for s in suits:
        sc = sorted(suits[s], key=lambda x: get_card_val(x['rank']))
        if len(sc) >= 3:
            for i in range(len(sc)):
                for j in range(i + 3, len(sc) + 1):
                    sub = sc[i:j]
                    if all(get_card_val(sub[k+1]['rank']) - get_card_val(sub[k]['rank']) == 1 for k in range(len(sub)-1)):
                        possible.append(sub)
    return possible

def calculate_best_score(hand):
    all_phoms = get_all_possible_phoms(hand)
    def find_min(rem_hand, phoms_left):
        cur_min = sum(get_card_val(c['rank']) for c in rem_hand)
        for i, phom in enumerate(phoms_left):
            if all(any(c['rank']==p['rank'] and c['suit']==p['suit'] for c in rem_hand) for p in phom):
                new_hand = [c for c in rem_hand if not any(c['rank']==p['rank'] and c['suit']==p['suit'] for p in phom)]
                res = find_min(new_hand, phoms_left[i+1:])
                if res < cur_min: cur_min = res
        return cur_min
    m_score = find_min(hand, all_phoms)
    return m_score, (m_score < sum(get_card_val(c['rank']) for c in hand))

# --- SOCKET EVENTS ---
def sync(code):
    r = rooms.get(code)
    if not r: return
    emit('sync', {
        'hands': r['hands'], 'player_discards': r['player_discards'], 
        'eaten_cards': r['eaten_cards'], 'turn': r['players'][r['turn_idx']] if r['phase'] != 'lobby' else None, 
        'phase': r['phase'], 'balances': r['balances'], 'players': r['players'], 'deck_count': len(r['deck'])
    }, room=code)

@socketio.on('create_room')
def on_create(data):
    user = data['username'].strip().lower()
    code = ''.join(random.choices(string.ascii_uppercase + string.digits, k=4))
    db_u = User.query.filter_by(username=user).first() or User(username=user)
    if not db_u.id: db.session.add(db_u); db.session.commit()
    rooms[code] = {
        "players": [user], "owner": user, "hands": {}, "balances": {user: db_u.balance},
        "player_discards": {user: []}, "eaten_cards": {user: []},
        "deck": [], "turn_idx": 0, "phase": "lobby", "discards_count": {user: 0}
    }
    join_room(code)
    emit('room_data', {'room': code, 'players': rooms[code]['players'], 'owner': user})
    sync(code)

@socketio.on('join_room')
def on_join(data):
    code, user = data['room'].upper(), data['username'].strip().lower()
    if code in rooms:
        room = rooms[code]
        if len(room['players']) >= 4 and user not in room['players']:
            emit('error', 'Phòng đã đầy!')
            return
        db_u = User.query.filter_by(username=user).first() or User(username=user)
        if not db_u.id: db.session.add(db_u); db.session.commit()
        if user not in room['players']:
            room['players'].append(user)
            room['balances'][user] = db_u.balance
            room['player_discards'][user], room['eaten_cards'][user] = [], []
            room['discards_count'][user] = 0
        join_room(code)
        emit('room_data', {'room': code, 'players': room['players'], 'owner': room['owner']}, room=code)
        sync(code)

@socketio.on('start_game')
def on_start(data):
    room = rooms.get(data['room'])
    if room and room['owner'] == data['user'] and len(room['players']) == 4:
        room['deck'] = create_deck()
        room['turn_idx'], room['phase'] = 0, "discard" # Owner starts by discarding
        for i, p in enumerate(room['players']):
            room['hands'][p] = [room['deck'].pop() for _ in range(10 if i == 0 else 9)]
            room['player_discards'][p], room['eaten_cards'][p], room['discards_count'][p] = [], [], 0
        sync(data['room'])

@socketio.on('action')
def on_action(data):
    code, user, r = data['room'], data['user'], rooms.get(data['room'])
    if not r or r['players'][r['turn_idx']] != user: return
    
    if data['type'] == 'draw' and r['phase'] == 'draw':
        r['hands'][user].append(r['deck'].pop())
        r['phase'] = 'discard'
    elif data['type'] == 'eat' and r['phase'] == 'draw':
        prev_p = r['players'][(r['turn_idx'] - 1) % 4]
        if r['player_discards'][prev_p]:
            target = r['player_discards'][prev_p][-1]
            if is_valid_eat(r['hands'][user], target):
                r['hands'][user].append(r['player_discards'][prev_p].pop())
                r['eaten_cards'][user].append(r['hands'][user][-1])
                r['phase'] = 'discard'
            else:
                emit('error', 'Không thể ăn bài này!')
                return
    elif data['type'] == 'discard' and r['phase'] == 'discard':
        c = data['card']
        r['hands'][user] = [x for x in r['hands'][user] if not (x['rank']==c['rank'] and x['suit']==c['suit'])]
        r['player_discards'][user].append(c)
        r['discards_count'][user] += 1
        if all(r['discards_count'][p] == 4 for p in r['players']):
            finalize(code)
            return
        r['turn_idx'] = (r['turn_idx'] + 1) % 4
        r['phase'] = 'draw'
    sync(code)

def finalize(code):
    r = rooms[code]
    res = []
    for p in r['players']:
        s, has = calculate_best_score(r['hands'][p])
        res.append({'user': p, 'score': s, 'is_mom': not has})
    res.sort(key=lambda x: (x['is_mom'], x['score']))
    pays = [60, -10, -20, -30]
    for i, item in enumerate(res):
        u = User.query.filter_by(username=item['user']).first()
        chg = -50 if item['is_mom'] else pays[i]
        u.balance += chg
        if i == 0: u.total_wins += 1
        r['balances'][u.username] = u.balance
    db.session.commit()
    r['phase'] = "lobby"
    emit('game_over', {'rankings': res, 'balances': r['balances']}, room=code)

@app.route('/')
def home(): return render_template('index.html', room_id=None)

@app.route('/rooms/<room_id>')
def game_room(room_id): return render_template('index.html', room_id=room_id.upper())

@app.route('/scoreboard')
def scoreboard():
    top = User.query.order_by(User.balance.desc()).limit(10).all()
    return render_template('scoreboard.html', players=top)

if __name__ == '__main__':
    socketio.run(app, host='0.0.0.0', port=5000, debug=True)