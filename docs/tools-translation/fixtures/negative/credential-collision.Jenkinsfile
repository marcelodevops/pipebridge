pipeline {
    agent any
    tools {
        jdk 'Corporate Java'
    }

    stages {
        stage('Build') {
            steps {
                withCredentials([string(credentialsId: 'demo-home', variable: 'JAVA_HOME')]) {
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
