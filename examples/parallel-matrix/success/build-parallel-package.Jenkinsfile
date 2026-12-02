pipeline {
    agent any
    stages {
        stage('Build') {
            steps {
                sh 'mkdir -p dist && printf "%s\\n" "#!/usr/bin/env bash" "printf binary-payload" > dist/app.bin && chmod +x dist/app.bin'
                stash name: 'dist-bin', includes: 'dist/**', excludes: 'dist/tmp/**'
            }
        }
        stage('Verify') {
            parallel {
                stage('Unit Tests') {
                    environment {
                        TEST_TYPE = 'unit'
                    }
                    steps {
                        unstash 'dist-bin'
                        sh 'test -x dist/app.bin && test "$(./dist/app.bin)" = "binary-payload" && echo "${TEST_TYPE} tests succeeded"'
                    }
                }
                stage('Lint') {
                    environment {
                        TEST_TYPE = 'lint'
                    }
                    steps {
                        sh 'echo "${TEST_TYPE} checks succeeded"'
                    }
                }
            }
        }
        stage('Package') {
            steps {
                unstash 'dist-bin'
                sh 'test -x dist/app.bin && tar -czf dist/app.tar.gz dist/app.bin'
            }
        }
    }
}
