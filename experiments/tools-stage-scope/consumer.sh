# Synthetic fixture: the launcher runs this as a child with scoped Java.
test "$PB_SYNTHETIC_TOKEN" = "not-a-secret"
test -z "${PB_SCOPE_HOME+x}"
test "$(cat pb-launcher-marker)" = before
java -version
javac -version
python3 - <<'PY'
import json, os, pathlib
base = json.loads(pathlib.Path(os.environ['RUNNER_TEMP'], 'pipebridge-stage-scope.json').read_text())
for key in ('JAVA_HOME_17_X64','JAVA_HOME_21_X64'):
    assert os.environ.get(key) == base[key], key
assert os.environ['PATH'].split(os.pathsep,1)[0] == os.environ['JAVA_HOME'] + '/bin'
PY
printf 'after' >> pb-launcher-marker
