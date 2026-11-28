pipeline {
    agent any
    environment {
        APP_NAME = 'pipebridge-demo'
    }
    stages {
        stage('Prepare') {
            steps {
                echo 'Preparing workspace'
            }
        }
        stage('Verify') {
            environment {
                SUITE = 'ci'
            }
            failFast false
            parallel {
                stage('Unit Tests') {
                    environment {
                        TEST_TYPE = 'unit'
                    }
                    steps {
                        sh 'printf "%s:%s:%s\\n" "$APP_NAME" "$SUITE" "$TEST_TYPE"'
                    }
                }
                stage('Lint') {
                    environment {
                        TEST_TYPE = 'lint'
                    }
                    steps {
                        sh 'printf "%s:%s:%s\\n" "$APP_NAME" "$SUITE" "$TEST_TYPE"'
                    }
                }
            }
        }
        stage('Summary') {
            steps {
                echo 'All parallel verification jobs completed'
            }
        }
    }
}
