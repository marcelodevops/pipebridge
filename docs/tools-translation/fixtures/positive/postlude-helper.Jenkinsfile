pipeline {
    agent any
    tools {
        jdk 'Corporate Java'
    }

    stages {
        stage('Build') {
            steps {
                checkJava()
            }
        }
        stage('Test') {
            steps {
                sh 'javac -version'
            }
        }
    }
}
def checkJava() {
    sh 'java -version'
}
