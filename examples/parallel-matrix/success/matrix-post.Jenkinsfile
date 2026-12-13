pipeline {
    agent any
    stages {
        stage('Prepare') {
            steps {
                sh 'mkdir -p out && printf "ready\\n" > out/summary.txt'
            }
        }
        stage('Build') {
            failFast false
            matrix {
                axes {
                    axis { name 'TARGET'; values 'linux', 'macos' }
                }
                stages {
                    stage('Build cell') {
                        steps {
                            sh 'printf "%s\\n" "$TARGET" > cell-result.txt'
                        }
                        post {
                            success { sh 'test "$(cat cell-result.txt)" = "$TARGET"' }
                            cleanup { sh 'rm -f cell-result.txt' }
                        }
                    }
                }
            }
        }
    }
    post {
        success { sh 'test "$(cat .pipebridge-finalizer/summary.txt)" = ready' }
        failure { echo 'A build job failed' }
        cleanup { sh 'rm -f .pipebridge-finalizer/summary.txt' }
    }
}
