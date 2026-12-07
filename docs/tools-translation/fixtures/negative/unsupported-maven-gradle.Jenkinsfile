pipeline {
    agent any
    tools {
        jdk 'Corporate Java'
        maven 'Maven Production'
        gradle 'Gradle Production'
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
