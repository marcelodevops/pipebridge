pipeline {
    agent any
    tools {
        jdk 'Corporate Java'
    }
    environment { JAVA_HOME = '/custom/java' }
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
