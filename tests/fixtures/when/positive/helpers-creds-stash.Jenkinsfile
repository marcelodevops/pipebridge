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
                unstash 'payload'
                deployHelper('production')
                withCredentials([string(credentialsId: 'deploy-token', variable: 'DEPLOY_TOKEN')]) {
                    sh 'echo "deploying"'
                }
            }
        }
    }
}

def deployHelper(String target) {
    sh "echo deploying to $target"
}
