pipeline {
    agent any
    tools {
        jdk '21.0.5+11'
    }

    stages {
        stage('Build') {
            steps {
                sh 'java -version'
            }
        }
        stage('Test') {
            steps {
                sh 'javac -version'
            }
        }
    }
}
