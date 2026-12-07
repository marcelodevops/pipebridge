pipeline {
    agent any
    environment {
        DEPLOY_ENV = 'production'
        FLAG_FALSE = 'false'
        FLAG_ZERO = '0'
        STR_NULL = 'null'
        EMPTY_VAL = ''
        UNICODE_VAL = 'café-✓'
        lower_case_var = 'matched'
    }
    stages {
        stage('Literal And Combinators') {
            when {
                allOf {
                    environment name: 'DEPLOY_ENV', value: 'production'
                    not {
                        environment name: 'FLAG_FALSE', value: 'true'
                    }
                    anyOf {
                        environment name: 'FLAG_ZERO', value: '0'
                        environment name: 'STR_NULL', value: 'null'
                    }
                }
                environment name: 'EMPTY_VAL', value: ''
                environment name: 'UNSET_VAR', value: ''
                environment name: 'LOWER_CASE_VAR', value: 'matched'
                environment name: 'UNICODE_VAL', value: 'café-✓'
            }
            steps {
                sh 'echo "matched all literal conditions"'
            }
        }
    }
}
