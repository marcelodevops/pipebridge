pipeline {
    agent any
    environment {
        DO_DEPLOY = 'yes'
    }
    stages {
        stage('Conditional Deploy') {
            when {
                environment name: 'DO_DEPLOY', value: 'yes'
            }
            steps {
                sh 'echo "prepare" > payload.txt'
                stash name: 'payload', includes: 'payload.txt'
                withCredentials([string(credentialsId: 'deploy-token', variable: 'DEPLOY_TOKEN')]) {
                    unstash 'payload'
                    sh 'echo "deploying"'
                }
            }
        }
    }
}
