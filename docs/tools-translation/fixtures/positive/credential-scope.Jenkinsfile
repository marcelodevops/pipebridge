pipeline {
    agent any
    tools {
        jdk 'Corporate Java'
    }

    stages {
        stage('Build') {
            steps {
                withCredentials([string(credentialsId: 'demo-token', variable: 'TOKEN')]) {
                    sh 'java -version'
                }
            }
        }
        stage('Test') {
            steps {
                sh 'javac -version'
            }
        }
    }
}
