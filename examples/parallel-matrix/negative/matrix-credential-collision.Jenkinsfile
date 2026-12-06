pipeline {
    agent any
    stages {
        stage('Credential Collision Matrix') {
            matrix {
                axes {
                    axis {
                        name 'API_TOKEN'
                        values 'staging', 'prod'
                    }
                }
                stages {
                    stage('Run') {
                        steps {
                            withCredentials([string(credentialsId: 'api-token-id', variable: 'api_token')]) {
                                sh 'echo "collides"'
                            }
                        }
                    }
                }
            }
        }
    }
}
