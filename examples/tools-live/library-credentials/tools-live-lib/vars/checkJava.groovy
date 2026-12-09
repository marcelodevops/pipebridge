def call() {
    sh 'test -z "${PB_SYNTHETIC_TOKEN+x}" && java -version && printf "%s\\n" library-ok > pb-library-marker'
}
