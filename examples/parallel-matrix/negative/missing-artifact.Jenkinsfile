pipeline {
    agent any
    stages {
        stage('Build') {
            steps {
                sh 'echo "building"'
            }
        }
        stage('Verify') {
            parallel {
                stage('Unit Tests') {
                    steps {
                        unstash 'nonexistent-bin'
                        sh 'echo "testing"'
                    }
                }
                stage('Lint') {
                    steps {
                        sh 'echo "linting"'
                    }
                }
            }
        }
    }
}
