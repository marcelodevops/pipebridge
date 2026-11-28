pipeline {
    agent any
    stages {
        stage('Build') {
            steps {
                sh 'echo "building"'
            }
        }
        stage('Verify') {
            failFast true
            parallel {
                stage('Unit Tests') {
                    steps {
                        sh 'echo "running unit tests"'
                    }
                }
                stage('Lint') {
                    steps {
                        sh 'echo "running lint"'
                    }
                }
            }
        }
    }
}
