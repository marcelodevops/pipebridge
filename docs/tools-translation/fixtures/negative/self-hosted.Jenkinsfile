pipeline {
    agent { label 'linux-builder' }
    tools {
        jdk 'Corporate Java'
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
