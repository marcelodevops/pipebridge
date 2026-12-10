test -z "${PB_SYNTHETIC_TOKEN+x}"
test "$(cat pb-launcher-marker)" = beforeafter
python3 - <<'PY'
import json, os, pathlib
base = json.loads(pathlib.Path(os.environ['RUNNER_TEMP'], 'pipebridge-stage-scope.json').read_text())
assert all(os.environ.get(key) == value for key, value in base.items())
print('Exact inherited value and presence verified inside consumer.')
PY
java -version
javac -version
