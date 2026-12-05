pipeline {
    agent any
    stages {
        stage('Deploy') {
            steps {
                withCredentials([string(credentialsId: 'deploy-token', variable: 'DEPLOY_TOKEN')]) {
                    sh 'echo "deploying with token"'
                }
                withCredentials([string(credentialsId: 'folder-secret', variable: 'FOLDER_SECRET')]) {
                    sh 'echo "using folder secret"'
                }
                withCredentials([string(credentialsId: 'existing-deploy-token', variable: 'ALT_TOKEN')]) {
                    sh 'echo "collision test"'
                }
                withCredentials([string(credentialsId: 'shared-api-key', variable: 'API_KEY')]) {
                    sh 'echo "ambiguous id test"'
                }
                withCredentials([string(credentialsId: 'vault-kv-token', variable: 'VAULT_TOKEN')]) {
                    sh 'echo "external provider test"'
                }
                withCredentials([string(credentialsId: 'missing-cred', variable: 'MISSING_VAR')]) {
                    sh 'echo "inaccessible vs missing test"'
                }
                withCredentials([usernamePassword(credentialsId: 'docker-hub', usernameVariable: 'DOCKER_USER', passwordVariable: 'DOCKER_PASS')]) {
                    sh 'echo "unsupported binding type"'
                }
            }
        }
    }
}
