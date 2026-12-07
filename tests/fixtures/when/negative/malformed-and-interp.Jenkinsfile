pipeline {
    agent any
    stages {
        stage('Interpolated Env') {
            when {
                environment name: 'DYNAMIC', value: "${BUILD_NUMBER}"
            }
            steps {
                sh 'echo interp'
            }
        }
        stage('Malformed Env') {
            when {
                environment name: 'ONLY_NAME'
            }
            steps {
                sh 'echo malformed'
            }
        }
    }
}
