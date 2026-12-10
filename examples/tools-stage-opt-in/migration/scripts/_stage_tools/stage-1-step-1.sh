test "$(java -version 2>&1 | head -1 | cut -d\" -f2)" = "17.0.13" && printf "before" > pb-stage-opt-marker
