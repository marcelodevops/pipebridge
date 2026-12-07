pipeline {
    agent any
    tools {
        jdk "${env.JAVA_INSTALLATION}"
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
