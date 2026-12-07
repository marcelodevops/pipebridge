pipeline {
    agent any
    stages {
        stage('Empty When') {
            when {
            }
            steps {
                sh 'echo empty'
            }
        }
        stage('Bad Not Arity') {
            when {
                not {
                    environment name: 'A', value: '1'
                    environment name: 'B', value: '2'
                }
            }
            steps {
                sh 'echo bad-not'
            }
        }
        stage('Empty AllOf') {
            when {
                allOf {
                }
            }
            steps {
                sh 'echo bad-allof'
            }
        }
    }
}
