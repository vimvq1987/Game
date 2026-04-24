import os, random, string
from flask import Flask, render_template, request
from flask_socketio import SocketIO, emit, join_room, leave_room

app = Flask(__name__)
app.config['SECRET_KEY'] = 'phom_gevent_2026'
# Switched to gevent for stability
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='gevent')

rooms = {}

# --- CARD LOGIC HELPERS ---
def create_deck():
    suits = ['♥', '♦', '♣', '♠']
    ranks = ['A', '2', '3', '4', '5', '6', '7', '8', '9', '10', 'J', 'Q', 'K']
    deck = [{'rank': r, 'suit': s, 'color': 'red' if s in ['♥', '♦'] else 'black'} for s in suits for r in ranks]
    random.shuffle(deck)
    return deck

def get_card_val(r):
    m = {'A': 1, 'J': 11, 'Q': 12, 'K': 13}
    return int(m.get(r, r))

def check_special_wins(hand):
    colors = [c['color'] for c in hand]
    if all(c == 'red' for c in colors): return True, "Ù TOÀN ĐỎ"
    if all(c == 'black' for c in colors): return True, "Ù TOÀN ĐEN"
    # Ù Khan: No pairs/runs
    for i in range(len(hand)):
        for j in range(i + 1, len(hand)):
            c1, c2 = hand[i], hand[j]
            v1, v2 = get_card_val(c1['rank']), get_card_val(c2['rank'])
            if v1 == v2 or (c1['suit'] == c2['suit'] and abs(v1 - v2) <= 2):
                return False, None
    return True, "Ù KHAN"

@app.route('/')
def index(): return render_template('index.html')

# --- LOBBY & OWNER LOGIC ---
@socketio.on('create_room')
def on_create(data):
    user = data['username'].strip().lower()
    code = ''.join(random.choices(string.ascii_uppercase + string.digits, k=4))
    rooms[code] = {
        "players": [user], "owner": user, "hands": {}, "balances": {user: 0},
        "discard_pile": [], "deck": [], "turn_idx": 0, "phase": "lobby",
        "last_discarder": None, "discards_count": {user: 0}, "last_winner": None,
        "sid_map": {request.sid: user}
    }
    join_room(code)
    emit('room_data', {'room': code, 'players': rooms[code]['players'], 'owner': user})

@socketio.on('join_room')
def on_join(data):
    code = data['room'].upper()
    user = data['username'].strip().lower()
    if code in rooms and len(rooms[code]['players']) < 4:
        room = rooms[code]
        if user not in room['players']:
            room['players'].append(user)
            room['balances'].setdefault(user, 0)
            room['discards_count'][user] = 0
        room['sid_map'][request.sid] = user
        join_room(code)
        emit('room_data', {'room': code, 'players': room['players'], 'owner': room['owner']}, room=code)
    else:
        emit('error', 'Room full or not found.')

@socketio.on('start_game')
def on_start(data):
    room = rooms.get(data['room'])
    if not room or room['owner'] != data['user'].strip().lower(): return
    if len(room['players']) < 4: return
    
    room['deck'] = create_deck()
    room['discard_pile'] = []
    room['phase'] = "playing"
    room['turn_idx'] = 0
    room['hands'] = {}
    for p in room['players']: room['discards_count'][p] = 0

    for i, p in enumerate(room['players']):
        count = 10 if i == 0 else 9
        room['hands'][p] = [room['deck'].pop() for _ in range(count)]
        is_win, win_type = check_special_wins(room['hands'][p])
        if is_win:
            tier = "super" if len(room['hands'][p]) == 10 else "standard"
            finalize_u(data['room'], p, f"STARTING {win_type}", tier)
            return
    sync_all(data['room'])

@socketio.on('quit_game')
def on_quit(data):
    terminate_game(data['room'], f"Player {data['user']} has quit. Game reset.")

@socketio.on('disconnect')
def on_disconnect():
    for code, room in rooms.items():
        if request.sid in room['sid_map']:
            user = room['sid_map'].pop(request.sid)
            if user in room['players']:
                room['players'].remove(user)
                if user == room['owner'] and room['players']:
                    room['owner'] = room['players'][0] # New owner
                if not room['players']:
                    del rooms[code]; return
                terminate_game(code, f"{user} disconnected. Match stopped.")
            break

def terminate_game(code, msg):
    if code in rooms:
        room = rooms[code]
        room['phase'] = "lobby"
        room['hands'] = {}
        room['discard_pile'] = []
        emit('game_terminated', {'msg': msg, 'players': room['players'], 'owner': room['owner']}, room=code)

# --- GAME ACTIONS ---
def sync_all(code):
    room = rooms[code]
    emit('sync', {
        'hands': room['hands'], 'pile': room['discard_pile'],
        'turn': room['players'][room['turn_idx']], 'phase': room['phase'],
        'balances': room['balances'], 'discards': room['discards_count']
    }, room=code)

def finalize_u(code, winner, win_type, tier="standard"):
    room = rooms[code]
    is_streak = (room['last_winner'] == winner)
    # Super Ù (180/60) or Standard (90/30)
    amt, penalty = (180, -60) if (tier == "super" or is_streak) else (90, -30)
    for p in room['players']:
        room['balances'][p] += amt if p == winner else penalty
    room['last_winner'] = winner
    room['phase'] = "lobby"
    emit('game_over', {'type': win_type, 'balances': room['balances']}, room=code)

@socketio.on('action')
def on_action(data):
    room = rooms.get(data['room'])
    user = data['user'].strip().lower()
    if not room or room['players'][room['turn_idx']] != user: return
    
    if data['type'] in ['draw', 'eat']:
        if data['type'] == 'eat' and room['discard_pile']:
            target = room['last_discarder']
            if target and room['discards_count'].get(target) == 4:
                room['balances'][user] += 20; room['balances'][target] -= 20
            room['hands'][user].append(room['discard_pile'].pop())
        else:
            room['hands'][user].append(room['deck'].pop())
        room['phase'] = 'discard'
    elif data['type'] == 'discard':
        card = data['card']
        room['hands'][user] = [c for c in room['hands'][user] if not (c['rank']==card['rank'] and c['suit']==card['suit'])]
        room['discard_pile'].append(card)
        room['discards_count'][user] += 1
        room['last_discarder'] = user
        room['turn_idx'] = (room['turn_idx'] + 1) % len(room['players'])
        room['phase'] = 'selection'
    sync_all(data['room'])

if __name__ == '__main__':
    # Flask-SocketIO will automatically use gevent if installed
    socketio.run(app, host='0.0.0.0', port=5000, debug=True)