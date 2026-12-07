pipeline {
    agent any
    tools {
        jdk 'Corporate Java'
        jdk 'Other Java'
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
