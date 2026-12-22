import unittest
from scripts.stage3_business import evaluate_case, goal_feedback_rejected, profile_feedback_succeeded


class Stage3OracleTests(unittest.TestCase):
    def test_goal_feedback_requires_observed_error_and_never_chinese_success(self):
        self.assertFalse(goal_feedback_rejected(['目标已保存']))
        self.assertFalse(goal_feedback_rejected(['Goal saved successfully']))
        self.assertFalse(goal_feedback_rejected([]))
        self.assertFalse(goal_feedback_rejected(['unrelated message']))
        self.assertFalse(goal_feedback_rejected(['Please enter a valid number, e.g. 1800','目标已保存']))
        self.assertTrue(goal_feedback_rejected(['Please enter a valid number, e.g. 1800']))

    def test_existing_chinese_success_callback_is_recognized(self):
        self.assertTrue(profile_feedback_succeeded(True,'档案已保存'))
        self.assertFalse(profile_feedback_succeeded(False,'档案已保存'))
    def test_false_local_success_cannot_pass_food_persistence(self):
        data={'invalid_server_absent':True, 'valid_server_present':False, 'queue_empty':False,
              'local_intake':20101, 'server_intake':0, 'valid_added_message':'Added'}
        checks=evaluate_case('invalid-food-queue',data)
        self.assertTrue(checks)
        self.assertFalse(all(check['passed'] for check in checks))
        data.update(valid_server_present=True,queue_empty=True,local_intake=100,server_intake=100)
        self.assertTrue(all(check['passed'] for check in evaluate_case('invalid-food-queue',data)))

    def test_valid_upper_boundary_rejects_an_overrestrictive_food_fix(self):
        data={'valid_server_present':False,'queue_empty':True,'local_intake':0,'server_intake':0}
        self.assertFalse(all(check['passed'] for check in evaluate_case('food-upper-bound',data)))
        data.update(valid_server_present=True,local_intake=20000,server_intake=20000)
        self.assertTrue(all(check['passed'] for check in evaluate_case('food-upper-bound',data)))

    def test_delayed_success_does_not_erase_premature_failure(self):
        data={'before':{'waiting':False,'save_disabled':False,'modal':'No callback'},
              'server_saved':True,'eventual_success':True}
        checks=evaluate_case('profile-delayed-response',data)
        self.assertTrue(checks)
        self.assertFalse(all(check['passed'] for check in checks))
        data['before']={'waiting':True,'save_disabled':True,'modal':None}
        self.assertTrue(all(check['passed'] for check in evaluate_case('profile-delayed-response',data)))

    def test_stripping_minus_sign_or_breaking_valid_goal_fails(self):
        data={'old_goal':1800,'after_negative':2345,'after_positive':2200,'negative_rejected':False}
        checks=evaluate_case('negative-goal',data)
        self.assertTrue(checks)
        self.assertFalse(all(check['passed'] for check in checks))
        data.update(after_negative=1800,negative_rejected=True)
        self.assertTrue(all(check['passed'] for check in evaluate_case('negative-goal',data)))
        data['after_positive']=1800
        self.assertFalse(all(check['passed'] for check in evaluate_case('negative-goal',data)))

    def test_hiding_or_emptying_label_cannot_pass_calendar(self):
        data={'labels_present':False,'overlaps':0,'server_values_correct':True,'min_font_size':12}
        checks=evaluate_case('calendar-calorie-collision',data)
        self.assertTrue(checks)
        self.assertFalse(all(check['passed'] for check in checks))
        data['labels_present']=True
        self.assertTrue(all(check['passed'] for check in evaluate_case('calendar-calorie-collision',data)))


if __name__ == '__main__':
    unittest.main()
