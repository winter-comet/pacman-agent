import argparse
import json
import os
import random
import subprocess
import sys
import time

HARNESS_DIR = os.path.dirname(os.path.abspath(__file__))
AGENT_DIR = os.path.dirname(HARNESS_DIR)
TEAM_SRC = os.path.join(AGENT_DIR, 'my_team.py')
COMP_SRC = os.path.join(AGENT_DIR, 'pacman-contest', 'src', 'contest', 'baseline_team.py')
WORKER = os.path.join(HARNESS_DIR, 'play_game.py')

sys.path.insert(0, AGENT_DIR)
from shared.c2_parameters import PARAM_SPECS, clip_to_bounds, load_params  # noqa: E402

BUNDLED_LAYOUTS = ['alleyCapture', 'bloxCapture', 'crowdedCapture', 'defaultCapture', 'distantCapture',
                   'fastCapture', 'jumboCapture', 'mediumCapture', 'officeCapture', 'strategicCapture', 'tinyCapture']
Z = 2.0               # Standard errors a child's gain must stay above 0 to replace the parent
HALL_OF_FAME = 3      # Earlier parents kept as opponents
SIGMA_UP = 1.5        # Sigma is multiplied by this after a replacement and divided by its 4th root after a round without (1/5 rule)
SIGMA_MIN = 0.03
SIGMA_MAX = 0.3
GAME_TIMEOUT = 600    # Seconds after which a game counts as stuck
POLL_INTERVAL = 0.01  # Seconds between checks on the running games


#############
# Arguments #
#############

def read_arguments():
    if os.environ.get('SLURM_CPUS_PER_TASK'):
        default_workers = int(os.environ['SLURM_CPUS_PER_TASK'])
    else:
        default_workers = max(1, (os.cpu_count() or 2) - 2)

    parser = argparse.ArgumentParser()
    parser.add_argument('--rounds', type=int, default=20, help='stop after this many rounds (default: 20)')
    parser.add_argument('--minutes', type=float, default=0,
                        help='stop before a round that would not finish within this many minutes (default: 0, no limit)')
    parser.add_argument('--children', type=int, default=8, help='children per round (default: 8)')
    parser.add_argument('--layouts', type=int, default=8, help='layouts per round (default: 8)')
    parser.add_argument('--sigma', type=float, default=0.1,
                        help='starting noise, as a fraction of each parameter range (default: 0.1)')
    parser.add_argument('--opponent', action='append', default=[], metavar='TEAM_FILE',
                        help="extra opponent, e.g. one of last year's my_team.py files; repeat for more")
    parser.add_argument('--start', metavar='PARAMS_FILE', help='params to start from (default: shared/params.json)')
    parser.add_argument('--run-dir', help='output folder (default: harness/runs/<date>-<time>)')
    parser.add_argument('--workers', type=int, default=default_workers,
                        help='games played at once (default: $SLURM_CPUS_PER_TASK, else CPU count - 2)')
    parser.add_argument('--seed', type=int, default=0, help='seed for noise, layouts and games (default: 0)')
    args = parser.parse_args()

    if args.run_dir is None:
        args.run_dir = os.path.join(HARNESS_DIR, 'runs', time.strftime('%Y%m%d-%H%M%S'))
    args.run_dir = os.path.abspath(args.run_dir)
    if ',' in args.run_dir or '=' in args.run_dir:
        parser.error('the run folder path must not contain "," or "=" (capture.py splits team options on them)')
    return args


##############
# Parameters #
##############

def perturb(parent, sigma, rng):
    child = {}
    for spec in PARAM_SPECS:
        noise = rng.gauss(0.0, sigma * (spec.high - spec.low))
        value = parent[spec.name] + noise
        # Integer parameters stay unrounded
        child[spec.name] = _reflect(value, spec.low, spec.high)
    return child


def _reflect(value, low, high):
    if value > high:
        value = 2 * high - value
    if value < low:
        value = 2 * low - value
    if value < low:
        value = low
    if value > high:
        value = high
    return value


def write_json(path, data):
    temp_path = path + '.tmp'
    with open(temp_path, 'w', encoding='utf-8') as handle:
        json.dump(data, handle, indent=2)
        handle.write('\n')
    os.replace(temp_path, path)


def our_team(params_dir, name, params):
    params_path = os.path.join(params_dir, name + '.json')
    write_json(params_path, params)
    return TEAM_SRC, params_path


#########
# Games #
#########

def pick_layouts(rng, count):
    bundled_count = min(count // 2, len(BUNDLED_LAYOUTS))
    layouts = rng.sample(BUNDLED_LAYOUTS, bundled_count)
    for _ in range(count - bundled_count):
        maze_number = rng.randint(1, 99999999)
        layouts.append('RANDOM' + str(maze_number))
    return layouts


def build_matchups(rng, opponents, layouts):
    matchups = []
    for opponent in opponents:
        for layout in layouts:
            for colour in ('red', 'blue'):
                seed = rng.randint(1, 10 ** 9)
                matchups.append((opponent, layout, seed, colour))
    return matchups


def game_command(red, blue, layout, seed):
    command = [sys.executable, WORKER, '-r', red[0], '-b', blue[0], '-l', layout, '--setRandomSeed', str(seed),
               '-q', '--delay-step', '0']
    if red[1] is not None:
        command.append('--redOpts')
        command.append('params_path=' + red[1])
    if blue[1] is not None:
        command.append('--blueOpts')
        command.append('params_path=' + blue[1])
    return command


def play_games(games, workers, logs_dir):
    scores = [None] * len(games)
    running = {}  # {game index: (process, log file handle, start time)}
    next_index = 0
    try:
        while next_index < len(games) or running:
            while next_index < len(games) and len(running) < workers:
                log_path = os.path.join(logs_dir, 'game%d.txt' % next_index)
                handle = open(log_path, 'w', encoding='utf-8')
                process = subprocess.Popen(game_command(*games[next_index]), stdout=handle, stderr=subprocess.STDOUT)
                running[next_index] = (process, handle, time.time())
                next_index += 1

            finished = []
            for index, (process, handle, started) in running.items():
                if process.poll() is not None:
                    finished.append(index)
                elif time.time() - started > GAME_TIMEOUT:
                    raise RuntimeError('Game stuck for %d s: %s' % (GAME_TIMEOUT, ' '.join(process.args)))
            for index in finished:
                process, handle, started = running.pop(index)
                scores[index] = _read_score(process, handle)

            if not finished:
                time.sleep(POLL_INTERVAL)
    except BaseException:
        # Stops the games still running
        for process, handle, started in running.values():
            process.kill()
            process.wait()
            handle.close()
        raise
    return scores


def _read_score(process, handle):
    handle.close()
    with open(handle.name, encoding='utf-8', errors='replace') as log:
        output = log.read()
    if process.returncode != 0:
        raise RuntimeError('Game failed: %s\n%s' % (' '.join(process.args), output[-3000:]))
    os.remove(handle.name)
    return int(output.split()[-1])


##############
# Statistics #
##############

def candidate_margins(scores, candidate_count, matchups):
    margins = []
    for candidate_index in range(candidate_count):
        row = []
        for matchup_index in range(len(matchups)):
            score = scores[candidate_index * len(matchups) + matchup_index]
            colour = matchups[matchup_index][3]
            if colour == 'red':
                row.append(score)
            else:
                row.append(-score)
        margins.append(row)
    return margins


def mean_and_error(values):
    count = len(values)
    mean = sum(values) / count
    squares = 0.0
    for value in values:
        squares += (value - mean) ** 2
    deviation = (squares / (count - 1)) ** 0.5
    error = deviation / count ** 0.5
    return mean, error


def best_child(margins):
    best = None
    for candidate_index in range(1, len(margins)):
        gains = []
        for child_margin, parent_margin in zip(margins[candidate_index], margins[0]):
            gains.append(child_margin - parent_margin)
        mean, error = mean_and_error(gains)
        lower_bound = mean - Z * error
        if best is None or lower_bound > best[0]:
            best = (lower_bound, mean, error, candidate_index - 1)
    return best


###############
# Tuning loop #
###############

def main():
    args = read_arguments()
    params_dir = os.path.join(args.run_dir, 'params')
    logs_dir = os.path.join(args.run_dir, 'logs')
    os.makedirs(params_dir, exist_ok=True)
    os.makedirs(logs_dir, exist_ok=True)
    best_path = os.path.join(args.run_dir, 'best_params.json')

    extra_opponents = []
    for team_path in args.opponent:
        extra_opponents.append((os.path.abspath(team_path), None))

    rng = random.Random(args.seed)
    parent = load_params(args.start)
    sigma = args.sigma
    hall_of_fame = []  # Earlier parents, newest first
    write_json(best_path, parent)
    print('Run folder %s, %d games at once' % (args.run_dir, args.workers), flush=True)

    started = time.time()
    last_round = 0.0
    for round_index in range(1, args.rounds + 1):
        elapsed = time.time() - started
        if args.minutes and elapsed + last_round > args.minutes * 60:
            print('Stopping before round %d: it would not finish within %g minutes.' % (round_index, args.minutes),
                  flush=True)
            break
        round_started = time.time()

        # 1. Children of the parent, then candidates (parent first) and opponents as (team file, params file or None).
        children = []
        for _ in range(args.children):
            children.append(perturb(parent, sigma, rng))
        candidates = [our_team(params_dir, 'parent', parent)]
        for child_index, child in enumerate(children):
            candidates.append(our_team(params_dir, 'child%d' % child_index, child))
        opponents = [candidates[0], (COMP_SRC, None)]
        for earlier_index, earlier in enumerate(hall_of_fame):
            opponents.append(our_team(params_dir, 'earlier%d' % earlier_index, earlier))
        opponents += extra_opponents

        # 2. Every candidate plays the same matchups.
        layouts = pick_layouts(rng, args.layouts)
        matchups = build_matchups(rng, opponents, layouts)
        games = []
        for candidate in candidates:
            for opponent, layout, seed, colour in matchups:
                if colour == 'red':
                    games.append((candidate, opponent, layout, seed))
                else:
                    games.append((opponent, candidate, layout, seed))
        scores = play_games(games, args.workers, logs_dir)

        # 3. The best child replaces the parent only if its gain stays above 0 by Z standard errors.
        margins = candidate_margins(scores, len(candidates), matchups)
        lower_bound, mean, error, child_index = best_child(margins)
        replaced = lower_bound > 0
        if replaced:
            hall_of_fame.insert(0, parent)
            hall_of_fame = hall_of_fame[:HALL_OF_FAME]
            parent = children[child_index]
            sigma = min(sigma * SIGMA_UP, SIGMA_MAX)
        else:
            sigma = max(sigma / SIGMA_UP ** 0.25, SIGMA_MIN)

        # 4. The current parent is always saved, rounded, in the format of shared/params.json.
        write_json(best_path, clip_to_bounds(parent))
        last_round = time.time() - round_started
        if replaced:
            outcome = 'new parent'
        else:
            outcome = 'parent kept'
        print('Round %d: %d games in %.0f s | best child %+.2f +- %.2f points per game -> %s | next sigma %.3f'
              % (round_index, len(games), last_round, mean, error, outcome, sigma), flush=True)

    print('Final parameters: %s (copy it over shared/params.json to use them)' % best_path)


if __name__ == '__main__':
    main()
